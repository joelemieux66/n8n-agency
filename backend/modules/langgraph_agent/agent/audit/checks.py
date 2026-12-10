"""Deterministic checks over a raw n8n workflow (the GET /workflows/{id} body).

Every check is a pure function of the workflow dict and returns Findings. Nothing
here touches a model or the network, so the whole layer is unit-testable and its
output is the evidence the assess node ranks. Finding messages never quote a
parameter value: the values may be secrets and the messages reach the model.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Iterable

SEVERITY_WEIGHT = {"high": 20, "medium": 8, "low": 3, "info": 0}

STICKY = "n8n-nodes-base.stickyNote"
_TRIGGER_MARKERS = ("trigger", "webhook", "n8n-nodes-base.start", "n8n-nodes-base.cron", "n8n-nodes-base.interval")
_MANUAL_TRIGGERS = ("manualtrigger", "n8n-nodes-base.start")
_HTTP_TYPES = ("n8n-nodes-base.httpRequest",)
_CODE_TYPES = ("n8n-nodes-base.code", "n8n-nodes-base.function", "n8n-nodes-base.functionItem")
_CODE_FIELDS = ("jsCode", "pythonCode", "functionCode", "code")
# Node types that cannot work without a credential attached.
_CREDENTIALED_TYPES = (
    "slack", "gmail", "googleSheets", "googleDrive", "notion", "airtable", "openAi", "anthropic",
    "postgres", "mysql", "mongoDb", "redis", "telegram", "discord", "hubspot", "salesforce",
    "stripe", "twilio", "sendGrid", "mailgun", "github", "gitlab", "jira", "trello", "asana",
)
_SECRET_KEY_RE = re.compile(r"(api[-_ ]?key|apikey|password|passwd|secret|token|authorization)", re.I)
_SECRET_VALUE_RES = (
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}"),
    re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
)
_NODE_REF_RES = (
    re.compile(r"\$\(\s*'([^']+)'\s*\)"),
    re.compile(r'\$\(\s*"([^"]+)"\s*\)'),
    re.compile(r"\$node\[\s*'([^']+)'\s*\]"),
    re.compile(r'\$node\[\s*"([^"]+)"\s*\]'),
)
_LARGE_WORKFLOW = 40


@dataclass(frozen=True)
class Finding:
    check: str
    severity: str  # high | medium | low | info
    node: str
    message: str
    fix: str

    def as_dict(self) -> dict:
        return asdict(self)


# ── helpers ──────────────────────────────────────────────────────────────────


def _nodes(wf: dict) -> list[dict]:
    return [n for n in (wf.get("nodes") or []) if isinstance(n, dict)]


def _functional(wf: dict) -> list[dict]:
    return [n for n in _nodes(wf) if n.get("type") != STICKY]


def _ntype(node: dict) -> str:
    return str(node.get("type") or "")


def _is_trigger(node: dict) -> bool:
    t = _ntype(node).lower()
    return any(m.lower() in t for m in _TRIGGER_MARKERS)


def _is_manual(node: dict) -> bool:
    t = _ntype(node).lower()
    return any(m in t for m in _MANUAL_TRIGGERS)


def _walk_strings(value: Any, path: str = "") -> Iterable[tuple[str, str]]:
    """Yield (path, string) for every string leaf in a parameters tree."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _walk_strings(v, f"{path}.{k}" if path else str(k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _walk_strings(v, f"{path}[{i}]")


def _incoming(wf: dict) -> set[str]:
    """Names of nodes that have at least one incoming connection."""
    targets: set[str] = set()
    for outputs in (wf.get("connections") or {}).values():
        if not isinstance(outputs, dict):
            continue
        for branches in outputs.values():
            for branch in branches or []:
                for edge in branch or []:
                    if isinstance(edge, dict) and edge.get("node"):
                        targets.add(str(edge["node"]))
    return targets


# ── checks ───────────────────────────────────────────────────────────────────


def check_error_workflow(wf: dict) -> list[Finding]:
    if (wf.get("settings") or {}).get("errorWorkflow"):
        return []
    return [Finding(
        "error_workflow_missing", "medium", "",
        "No error workflow is set, so failures raise nothing outside n8n.",
        "Open Workflow Settings and set Error Workflow to your alerting workflow.",
    )]


def check_triggers(wf: dict) -> list[Finding]:
    nodes = _functional(wf)
    triggers = [n for n in nodes if _is_trigger(n)]
    if not nodes:
        return [Finding("empty_workflow", "high", "", "The workflow has no nodes.",
                        "Add a trigger and at least one action.")]
    if not triggers:
        return [Finding(
            "no_trigger", "high", "",
            "No trigger node: the workflow can never start on its own.",
            "Add a Schedule, Webhook, or app trigger as the first node.",
        )]
    out = []
    if all(_is_manual(t) for t in triggers):
        out.append(Finding(
            "manual_only", "info", triggers[0].get("name", ""),
            "Only a manual trigger: the workflow will not run unattended.",
            "Add a Schedule or Webhook trigger if this is meant to run in production.",
        ))
    elif not wf.get("active", False):
        out.append(Finding(
            "inactive_with_trigger", "info", "",
            "The workflow has an automatic trigger but is not active.",
            "Activate it, or archive it if it is retired.",
        ))
    return out


def check_disabled_nodes(wf: dict) -> list[Finding]:
    return [
        Finding("disabled_node", "low", n.get("name", ""), "Node is disabled; data passes straight through it.",
                "Re-enable the node or remove it so the flow reads as intended.")
        for n in _functional(wf) if n.get("disabled")
    ]


def check_orphans(wf: dict) -> list[Finding]:
    fed = _incoming(wf)
    return [
        Finding("orphan_node", "medium", n.get("name", ""),
                "Node has no incoming connection and is not a trigger, so it never runs.",
                "Connect it to the flow or delete it.")
        for n in _functional(wf) if not _is_trigger(n) and n.get("name") not in fed
    ]


def check_dangling_connections(wf: dict) -> list[Finding]:
    names = {n.get("name") for n in _nodes(wf)}
    out = []
    for source, outputs in (wf.get("connections") or {}).items():
        if source not in names:
            out.append(Finding("dangling_connection", "high", str(source),
                               "A connection starts from a node that no longer exists.",
                               "Remove the stale connection or restore the node."))
        if not isinstance(outputs, dict):
            continue
        for branches in outputs.values():
            for branch in branches or []:
                for edge in branch or []:
                    target = edge.get("node") if isinstance(edge, dict) else None
                    if target and target not in names:
                        out.append(Finding("dangling_connection", "high", str(source),
                                           "A connection points at a node that no longer exists.",
                                           "Reconnect the output to an existing node."))
    return out


def check_node_references(wf: dict) -> list[Finding]:
    names = {n.get("name") for n in _nodes(wf)}
    out = []
    for n in _functional(wf):
        seen: set[str] = set()
        for _, s in _walk_strings(n.get("parameters") or {}):
            for rx in _NODE_REF_RES:
                for ref in rx.findall(s):
                    if ref not in names and ref not in seen:
                        seen.add(ref)
                        out.append(Finding(
                            "unknown_node_reference", "high", n.get("name", ""),
                            f"An expression references a node named '{ref}' that does not exist.",
                            "Point the expression at the correct node name, or rename the node back.",
                        ))
    return out


def check_hardcoded_secrets(wf: dict) -> list[Finding]:
    out = []
    for n in _functional(wf):
        flagged: set[str] = set()
        for path, s in _walk_strings(n.get("parameters") or {}):
            if s.startswith("="):  # an expression, usually a credential or env lookup
                continue
            leaf = path.rsplit(".", 1)[-1]
            looks_like_value = any(rx.search(s) for rx in _SECRET_VALUE_RES)
            named_secret = bool(_SECRET_KEY_RE.search(leaf)) and len(s.strip()) >= 8 and " " not in s.strip()
            if (looks_like_value or named_secret) and path not in flagged:
                flagged.add(path)
                out.append(Finding(
                    "hardcoded_secret", "high", n.get("name", ""),
                    f"Parameter '{path}' appears to hold a literal secret.",
                    "Move it into an n8n credential and reference the credential from the node.",
                ))
    return out


def check_http_nodes(wf: dict) -> list[Finding]:
    out = []
    for n in _functional(wf):
        if _ntype(n) not in _HTTP_TYPES:
            continue
        name = n.get("name", "")
        if not n.get("retryOnFail"):
            out.append(Finding("http_no_retry", "low", name, "HTTP Request has no retry on failure.",
                               "Enable Retry On Fail in the node settings (2 to 3 tries with a short wait)."))
        if not ((n.get("parameters") or {}).get("options") or {}).get("timeout"):
            out.append(Finding("http_no_timeout", "low", name,
                               "HTTP Request has no timeout, so a hung endpoint hangs the run.",
                               "Set Options > Timeout on the node (for example 30000 ms)."))
    return out


def check_code_nodes(wf: dict) -> list[Finding]:
    out = []
    for n in _functional(wf):
        if _ntype(n) not in _CODE_TYPES:
            continue
        params = n.get("parameters") or {}
        code = next((params[f] for f in _CODE_FIELDS if isinstance(params.get(f), str)), None)
        if code is not None and not code.strip():
            out.append(Finding("empty_code", "high", n.get("name", ""), "Code node has no code.",
                               "Add the script or remove the node."))
    return out


def check_credentials(wf: dict) -> list[Finding]:
    out = []
    for n in _functional(wf):
        if n.get("credentials"):
            continue
        t = _ntype(n)
        params = n.get("parameters") or {}
        auth = str(params.get("authentication") or "none").lower()
        needs = any(k.lower() in t.lower() for k in _CREDENTIALED_TYPES) or auth not in ("none", "")
        if needs and not _is_trigger(n):
            out.append(Finding("missing_credentials", "medium", n.get("name", ""),
                               "Node needs a credential but none is attached.",
                               "Select or create the credential in the node's Credential field."))
    return out


def check_settings(wf: dict) -> list[Finding]:
    out = []
    settings = wf.get("settings") or {}
    if settings.get("executionOrder") == "v0":
        out.append(Finding("legacy_execution_order", "low", "", "Legacy (v0) execution order is enabled.",
                           "Switch Workflow Settings > Execution Order to v1 and re-test branches."))
    if wf.get("pinData"):
        out.append(Finding("pinned_data", "info", "",
                           "Pinned data is present; production runs may not see real inputs.",
                           "Unpin data before relying on the workflow in production."))
    return out


def check_size(wf: dict) -> list[Finding]:
    count = len(_functional(wf))
    if count <= _LARGE_WORKFLOW:
        return []
    return [Finding("large_workflow", "info", "", f"{count} nodes in one workflow.",
                    "Split cohesive sections into sub-workflows (Execute Workflow) to keep it testable.")]


CHECKS = (
    check_error_workflow,
    check_triggers,
    check_disabled_nodes,
    check_orphans,
    check_dangling_connections,
    check_node_references,
    check_hardcoded_secrets,
    check_http_nodes,
    check_code_nodes,
    check_credentials,
    check_settings,
    check_size,
)

_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}


def run_checks(wf: dict) -> list[Finding]:
    """Every check, findings sorted by severity then node name."""
    found: list[Finding] = []
    for check in CHECKS:
        found.extend(check(wf))
    return sorted(found, key=lambda f: (_ORDER.get(f.severity, 9), f.node, f.check))


def score(findings: Iterable[Finding]) -> int:
    """100 minus weighted findings, floored at 0."""
    return max(0, 100 - sum(SEVERITY_WEIGHT.get(f.severity, 0) for f in findings))


def digest(wf: dict) -> dict:
    """What the model gets to see: names, types, and structure. Never parameter values."""
    nodes = _nodes(wf)
    return {
        "id": wf.get("id", ""),
        "name": wf.get("name", ""),
        "active": bool(wf.get("active", False)),
        "node_count": len([n for n in nodes if n.get("type") != STICKY]),
        "error_workflow_set": bool((wf.get("settings") or {}).get("errorWorkflow")),
        "nodes": [
            {
                "name": n.get("name", ""),
                "type": _ntype(n).split(".")[-1],
                "disabled": bool(n.get("disabled")),
                "has_credentials": bool(n.get("credentials")),
            }
            for n in nodes if n.get("type") != STICKY
        ],
    }
