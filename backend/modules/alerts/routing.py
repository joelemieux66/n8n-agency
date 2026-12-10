"""Who hears about an alert. Pure and table-tested.

Four routes, and only `owner` obligates. Owner, then backup owner, then the
catch-all: an alert reaches its owner or the catch-all and never falls between
them. One recipient reached several ways gets one row, at its highest-ranked route.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from backend.modules.alerts import constants as C

ROUTE_RANK = {"owner": 0, "source_admin": 1, "subscription": 2, "catch_all": 3}


@dataclass(frozen=True)
class Recipient:
    kind: str          # destination | owner
    key: str           # destination id, or owner id
    channel: str       # slack | discord | webhook
    route: str
    subscription_id: Optional[int] = None
    target: str = ""   # slack channel or user id for owners


def obligated_owner(owners: list[dict]) -> Optional[dict]:
    """The confirmed primary who can be reached, else the earliest reachable backup, else nobody."""
    reachable = [o for o in owners if o.get("slack_user_id")]
    for o in reachable:
        if o.get("role") == "primary":
            return o
    backups = sorted((o for o in reachable if o.get("role") == "backup"),
                     key=lambda o: (o.get("created_at", 0), o.get("id", 0)))
    return backups[0] if backups else None


def _wants(sub: dict, alert: dict, transition: str) -> bool:
    kinds = {k.strip() for k in (sub.get("kinds") or "").split(",") if k.strip()}
    if kinds and alert["kind"] not in kinds:
        return False
    floor = C.SEVERITY_ORDER.get(sub.get("min_severity") or "low", 1)
    if C.SEVERITY_ORDER.get(alert.get("severity", "high"), 3) < floor:
        return False
    if transition == "recovered" and not sub.get("recoveries", True):
        return False
    return True


def _scope_contains(sub: dict, alert: dict, workspace_ids: dict[str, list[str]]) -> bool:
    st, sid = sub.get("scope_type"), sub.get("scope_id") or ""
    if st == "fleet":
        return True
    if st == "instance":
        return sid == alert.get("instance_id")
    if st == "workflow":
        inst, _, wf = sid.partition(":")
        return inst == alert.get("instance_id") and wf == alert.get("workflow_id")
    if st == "workspace":
        return alert.get("instance_id") in (workspace_ids.get(sid) or [])
    return False


def recipients_for(
    alert: dict,
    transition: str,
    owners: list[dict],
    subscriptions: list[dict],
    destinations: dict[str, dict],
    workspace_ids: dict[str, list[str]],
) -> list[Recipient]:
    found: dict[str, Recipient] = {}

    def add(r: Recipient) -> None:
        cur = found.get(r.kind + ":" + r.key)
        if cur is None or ROUTE_RANK[r.route] < ROUTE_RANK[cur.route]:
            found[r.kind + ":" + r.key] = r

    owner = obligated_owner(owners) if alert.get("workflow_id") else None
    if owner is not None:
        add(Recipient("owner", str(owner["id"]), "slack", "owner", target=owner["slack_user_id"]))

    for sub in subscriptions:
        dest = destinations.get(sub.get("destination_id") or "")
        if not dest or not dest.get("enabled", True):
            continue
        is_catch_all = sub.get("scope_type") == "fleet" and sub.get("scope_filter") == "unowned"
        if is_catch_all:
            if owner is not None or not _wants(sub, alert, transition):
                continue
            add(Recipient("destination", dest["id"], dest["type"], "catch_all", sub.get("id")))
            continue
        if not _scope_contains(sub, alert, workspace_ids) or not _wants(sub, alert, transition):
            continue
        add(Recipient("destination", dest["id"], dest["type"], "subscription", sub.get("id")))

    return sorted(found.values(), key=lambda r: (ROUTE_RANK[r.route], r.kind, r.key))
