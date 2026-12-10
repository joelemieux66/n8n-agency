"""Feature switches: which surfaces this installation shows and serves.

A profile picks a default set; per-feature overrides adjust it. Core features
cannot be switched off. State lives in config.json under "features" and is
read through a small mtime cache so the HTTP gate stays cheap.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from fastapi import HTTPException

from backend import config as _config


@dataclass(frozen=True)
class Feature:
    id: str
    label: str
    description: str
    group: str
    views: tuple[str, ...] = ()
    settings_tabs: tuple[str, ...] = ()
    api_prefixes: tuple[str, ...] = ()
    api_allow: tuple[str, ...] = ()  # paths that stay open while the feature is off (ingest)
    widgets: tuple[str, ...] = ()
    core: bool = False
    requires: tuple[str, ...] = ()


CATALOG: tuple[Feature, ...] = (
    Feature("overview", "Overview", "Dashboards and widgets.", "core", views=("dashboard",), core=True),
    Feature("workflows", "Workflows", "Workflow list, detail and executions.", "core", views=("workflows",),
            core=True),
    Feature("errors", "Executions / Errors", "Failed executions and error grouping.", "core", views=("errors",),
            core=True),
    Feature("instances", "Instances", "Connected n8n instances and workspaces.", "core",
            settings_tabs=("instances",), core=True),
    Feature("secrets", "Secrets", "Encrypted credential store.", "core", views=("secrets",),
            settings_tabs=("secrets",), core=True),
    Feature("admin", "Admin and settings", "Users, themes, modules, platform.", "core",
            views=("admin", "settings"), settings_tabs=("themes", "modules", "platform"), core=True),

    Feature("promote", "Promote", "Instance-to-instance workflow promotion with rollback.", "operate",
            views=("promote",), api_prefixes=("/api/promote",)),
    Feature("templates", "Templates", "Versioned workflow templates rolled out to instances and groups, "
            "with sync status and diffs per copy.", "operate",
            views=("templates",), api_prefixes=("/api/templates",), requires=("promote",)),
    Feature("observe", "Observe", "Per-execution OpenTelemetry traces and silent-failure detection.", "operate",
            views=("observe",), api_prefixes=("/api/otel",), api_allow=("/api/otel/v1",)),
    Feature("reliability", "Reliability", "Workflows judged against their own history.", "operate",
            views=("reliability",), api_prefixes=("/api/reliability",)),
    Feature("queues", "Workers", "Queue depth, worker readiness and Redis health per queue-mode instance.",
            "operate", views=("queues",), widgets=("workers",), api_prefixes=("/api/queues",)),
    Feature("alerts", "Alerts", "Failure incidents, owners, Slack and webhook routing.", "operate",
            settings_tabs=("alerts", "error-handler"), api_prefixes=("/api/alerts",)),
    Feature("activity", "Activity", "Events pushed by n8n log streaming.", "operate", views=("activity",)),
    Feature("insights", "Insights", "Execution analytics and the consumption meter.", "operate",
            views=("insights",), api_prefixes=("/api/insights",)),
    Feature("consumption", "Consumption meter", "Successful executions against an allowance.", "operate",
            api_prefixes=("/api/insights/consumption",), requires=("insights",)),
    Feature("llm_cost", "LLM Cost", "Provider spend, quotas and burn.", "operate", views=("llm-cost",),
            api_prefixes=("/api/llm-cost",), api_allow=("/api/llm-cost/ingest",)),
    Feature("log_streaming", "Log streaming", "Switching an instance from polling to pushed n8n events. "
            "Off: no instance can be moved to push; one already on push keeps sending.", "operate"),
    Feature("external_secrets", "External secrets", "New secret-provider connections on n8n instances.",
            "operate"),
    Feature("containers", "Containers and clusters", "Docker bundles and Kubernetes releases.", "operate",
            views=("containers",), settings_tabs=("targets",), api_prefixes=("/api/containers", "/api/k8s")),

    Feature("agents", "Agents", "LangGraph fleet, agent builder and captured sessions.", "build",
            views=("agents",), widgets=("langgraph",), api_prefixes=("/api/langgraph",)),
    Feature("codelab", "Code Lab", "Code-node editor and workflow builder.", "build", views=("codelab",)),
    Feature("harness", "Harness", "Workspace vault, sources, connectors, agent instructions.", "build",
            views=("knowledge", "notes"), api_prefixes=("/api/notes",)),
    Feature("assistant", "AI assistant", "Chat, model settings and MCP servers.", "build",
            views=("assistant",), settings_tabs=("assistant", "mcp"),
            widgets=("assistant",)),
    Feature("dashboard_mcp", "Dashboard MCP server", "The MCP endpoint at /api/mcp-dashboard for outside agents.",
            "build"),

    Feature("backup", "Import and export", "Workflow import, export and backups.", "admin",
            views=("import", "backup")),
    Feature("sso_ldap", "n8n sign-in settings", "Saving OIDC, SAML and MFA enforcement on n8n instances.", "admin"),
)

BY_ID: dict[str, Feature] = {f.id: f for f in CATALOG}

_ALL = tuple(f.id for f in CATALOG)
_CORE = tuple(f.id for f in CATALOG if f.core)
# Switches guarded in the route, not by an API prefix. On in every profile; off only by an override.
_ROUTE_GATED = ("dashboard_mcp", "log_streaming", "external_secrets", "sso_ldap")
# `feature_overrides` names from the removed licence module that carry over to a switch of the same id.
LEGACY_OVERRIDES = _ROUTE_GATED
LEGACY_MARKER = "feature_overrides_carried_v1"

PROFILES: dict[str, dict] = {
    "agency": {
        "label": "Agency",
        "description": "Many clients, many instances: health, alerts, consumption and promotion. No build tooling.",
        "on": _CORE + _ROUTE_GATED + ("promote", "templates", "observe", "reliability", "queues", "alerts",
                                      "insights", "consumption", "llm_cost", "backup"),
    },
    "msp": {
        "label": "MSP / hosting partner",
        "description": "Agency set plus container and cluster management and the event stream.",
        "on": _CORE + _ROUTE_GATED + ("promote", "templates", "observe", "reliability", "queues", "alerts",
                                      "activity", "insights", "consumption", "llm_cost", "containers", "backup"),
    },
    "enterprise": {
        "label": "Enterprise platform team",
        "description": "Every operating surface plus the build tooling.",
        "on": _ALL,
    },
    "builder": {
        "label": "Builder",
        "description": "One person, a few instances: workflows, Code Lab, agents, the harness. No fleet meters.",
        "on": _CORE + _ROUTE_GATED + ("codelab", "agents", "harness", "assistant", "backup"),
    },
    "everything": {"label": "Everything", "description": "All features on.", "on": _ALL},
}

DEFAULT_PROFILE = "everything"

def _raw_state() -> dict:
    return _config.features_state()


def profile_id() -> Optional[str]:
    p = _raw_state().get("profile")
    return p if p in PROFILES else None


def overrides_raw() -> dict:
    """Stored overrides as they are, unknown feature ids included."""
    raw = _raw_state().get("overrides")
    return dict(raw) if isinstance(raw, dict) else {}


def overrides() -> dict[str, bool]:
    raw = _raw_state().get("overrides") or {}
    return {k: bool(v) for k, v in raw.items() if k in BY_ID}


def enabled_set() -> frozenset[str]:
    """Resolved feature ids: profile defaults, then overrides, then dependencies and core."""
    base = set(PROFILES[profile_id() or DEFAULT_PROFILE]["on"])
    for fid, on in overrides().items():
        (base.add if on else base.discard)(fid)
    base.update(_CORE)
    changed = True
    while changed:
        changed = False
        for fid in list(base):
            if any(req not in base for req in BY_ID[fid].requires):
                base.discard(fid)
                changed = True
    return frozenset(base)


def enabled(feature_id: str) -> bool:
    """Unknown ids are on, so a surface without a catalog entry never disappears."""
    if feature_id not in BY_ID:
        return True
    return feature_id in enabled_set()


def require(feature_id: str) -> None:
    """Route guard: 404 `feature_disabled` when the feature is switched off."""
    if not enabled(feature_id):
        raise HTTPException(status_code=404, detail="feature_disabled")


def gate(path: str) -> Optional[str]:
    """The disabled feature whose API prefix owns `path`, or None. Longest prefix wins."""
    on = enabled_set()
    best: Optional[tuple[int, str]] = None
    for f in CATALOG:
        for allow in f.api_allow:
            if path == allow or path.startswith(allow + "/"):
                return None
        for prefix in f.api_prefixes:
            if path == prefix or path.startswith(prefix + "/"):
                if best is None or len(prefix) > best[0]:
                    best = (len(prefix), f.id)
    if best is None or best[1] in on:
        return None
    return best[1]


def set_state(profile: Optional[str] = None, override: Optional[dict[str, Optional[bool]]] = None,
              reset_overrides: bool = False) -> dict:
    """Persist a profile choice and/or per-feature overrides. None in `override` clears one.

    Each switch is its own stored row, so two operators changing different switches both keep theirs."""
    if profile is not None and profile not in PROFILES:
        raise ValueError(f"unknown profile {profile!r}")
    for fid, val in (override or {}).items():
        f = BY_ID.get(fid)
        if f is None:
            raise ValueError(f"unknown feature {fid!r}")
        if f.core and val is False:
            raise ValueError(f"{fid} is a core feature and cannot be switched off")
    _config.write_features(profile, override, reset_overrides=reset_overrides and profile is not None)
    return summary()


def carry_legacy_overrides() -> list[str]:
    """Boot step, once: a `feature_overrides.<id> = false` left in config.json switches that feature off.

    Returns the ids switched off. An override already set for the feature wins. A marker under
    config["_migrations"] stops a later boot from repeating it; the old key is left in place, unread.
    """
    legacy = _config.settings_store.get("feature_overrides")
    marker = dict(_config.settings_store.get("_migrations") or {})
    if not isinstance(legacy, dict) or marker.get(LEGACY_MARKER):
        return []
    cur = overrides_raw()
    carried = [fid for fid in LEGACY_OVERRIDES if fid in legacy and not legacy[fid] and fid not in cur]
    if carried:
        _config.write_features(overrides={fid: False for fid in carried})
    marker[LEGACY_MARKER] = True
    _config.settings_store.put("_migrations", marker)
    return carried


def summary() -> dict:
    on = enabled_set()
    pid = profile_id()
    ov = overrides()
    return {
        "profile": pid,
        "profiles": [{"id": k, **{kk: vv for kk, vv in v.items() if kk != "on"}, "on": sorted(v["on"])}
                     for k, v in PROFILES.items()],
        "features": [
            {
                "id": f.id, "label": f.label, "description": f.description, "group": f.group,
                "core": f.core, "requires": list(f.requires), "enabled": f.id in on,
                "override": ov.get(f.id), "views": list(f.views), "settings_tabs": list(f.settings_tabs),
                "widgets": list(f.widgets),
            }
            for f in CATALOG
        ],
    }


def client_map() -> dict:
    """What the frontend needs on boot: enabled ids and surface-to-feature maps."""
    on = enabled_set()
    return {
        "enabled": {f.id: f.id in on for f in CATALOG},
        "views": {v: f.id for f in CATALOG for v in f.views},
        "settings_tabs": {t: f.id for f in CATALOG for t in f.settings_tabs},
        "widgets": {w: f.id for f in CATALOG for w in f.widgets},
        "profile": profile_id(),
    }
