"""agd:sandbox_probe: after a bundle with a sandbox API member deploys, create a
sandbox, run a command in it, delete it, and report what came back."""

from __future__ import annotations

import logging

from backend.modules.docker_mgr import client as docker_client
from backend.modules.docker_mgr import sandbox_probe
from backend.modules.docker_mgr.post_deploy_hooks import HookResult

logger = logging.getLogger(__name__)

NAME = "agd:sandbox_probe"


async def run(container_id: str) -> HookResult:
    try:
        info = await docker_client.inspect_container(container_id)
    except Exception as exc:  # noqa: BLE001
        return HookResult(hook=NAME, ok=False, reason=f"inspect failed: {exc}")
    labels = (info.get("Config") or {}).get("Labels") or {}
    template_id = labels.get("ageniusdesk.template", "")
    instance_name = labels.get("ageniusdesk.instance", "")
    if not template_id or not instance_name:
        return HookResult(hook=NAME, ok=False, reason="container carries no template labels")
    result = await sandbox_probe.probe_bundle(template_id, instance_name)
    ok = bool(result.get("ok"))
    return HookResult(hook=NAME, ok=ok, reason="" if ok else str(result.get("error") or "probe failed"),
                      details=result)
