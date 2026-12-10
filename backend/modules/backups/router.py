"""Scheduled-backup API routes.

Workspace operators manage snapshots for their own instances. Installation
administrators manage the shared scheduler and offsite backup destination.
"""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from backend import audit
from backend.auth_gate import require_role
from backend.config import instance_ids_in
from backend.modules.backups import remote as remote_sink
from backend.modules.backups import service
from backend.roles import require_install_admin
from backend.scheduler import scheduler
from backend.workspaces import current_org, current_workspace, scope_filter

router = APIRouter(prefix="/api/backups", tags=["backups"])

_operator = Depends(require_role("operator"))
_install_admin = Depends(require_install_admin)

JOB_ID = "workflow-backup"


def register_job() -> None:
    """Register the backup job with the scheduler (idempotent)."""
    scheduler.register(JOB_ID, service.run_backup, interval_fn=service.interval_seconds,
                       enabled_fn=service.is_enabled)


class RemoteSettings(BaseModel):
    enabled: bool | None = None
    bucket: str | None = None
    prefix: str | None = None
    endpoint_url: str | None = None
    region: str | None = None
    access_key_id_ref: str | None = None
    secret_access_key_ref: str | None = None
    mirror_retention: bool | None = None
    encrypt: bool | None = None


class BackupSettings(BaseModel):
    enabled: bool | None = None
    interval_hours: int | None = None
    retention: int | None = None
    active_only: bool | None = None
    remote: RemoteSettings | None = None


def _with_redacted_remote(st: dict) -> dict:
    """Never return resolved credential values; the $VAR ref names are safe."""
    out = dict(st)
    out["remote"] = remote_sink.redacted(st.get("remote"))
    return out


@router.get("/settings", dependencies=[_install_admin])
async def get_settings():
    st = service.get_settings()
    if not any(j["id"] == JOB_ID for j in scheduler.status()):
        register_job()
    job = next((j for j in scheduler.status() if j["id"] == JOB_ID), None)
    return {"settings": _with_redacted_remote(st), "job": job}


@router.put("/settings", dependencies=[_install_admin])
async def update_settings(patch: BackupSettings):
    changes = patch.model_dump(exclude_none=True)
    effective = service.save_settings(changes)
    audit.record("backups.settings_updated", fields=sorted(changes))
    return {"settings": _with_redacted_remote(effective)}


@router.post("/test-remote", dependencies=[_install_admin])
async def test_remote(patch: RemoteSettings | None = None):
    """Validate the offsite destination with a put+delete probe. Tests the given
    overrides merged onto the saved config (without persisting), so an operator
    can check settings before saving. Credentials still resolve from the secret
    store via their $VAR refs."""
    cfg = dict(service.get_settings()["remote"])
    if patch is not None:
        cfg.update(patch.model_dump(exclude_none=True))
    return await remote_sink.test_remote(cfg)


def _backup_instances(workspace: str) -> list[str] | None:
    allowed = scope_filter(workspace)
    if allowed is None and current_org() is not None:
        # An org that owns all current instances still does not own orphan snapshots.
        return instance_ids_in(workspace)
    return allowed


@router.get("", dependencies=[_operator])
async def list_backups(workspace: str = Depends(current_workspace)):
    return {"instances": service.list_backups(_backup_instances(workspace)), "workspace": workspace}


@router.post("/run", dependencies=[_install_admin])
async def run_now():
    """Trigger a backup immediately and return its summary."""
    if not any(j["id"] == JOB_ID for j in scheduler.status()):
        register_job()
    result = await scheduler.run_now(JOB_ID)
    audit.record("backups.run", outcome=result.get("last_status") or "skipped")
    return result


def _snapshot_scope(instance_id: str, workspace: str = Depends(current_workspace)) -> None:
    allowed = _backup_instances(workspace)
    if allowed is not None and instance_id not in allowed:
        raise HTTPException(status_code=404, detail="Backup not found")


@router.get("/{instance_id}/{filename}", dependencies=[_operator, Depends(_snapshot_scope)])
async def download_backup(instance_id: str, filename: str):
    path = service.resolve_backup_path(instance_id, filename)
    if path is None:
        raise HTTPException(status_code=404, detail="Backup not found")
    return FileResponse(path, media_type="application/json", filename=filename)


@router.delete("/{instance_id}/{filename}", dependencies=[_operator, Depends(_snapshot_scope)])
async def delete_backup(instance_id: str, filename: str):
    if not service.delete_backup(instance_id, filename):
        raise HTTPException(status_code=404, detail="Backup not found")
    audit.record("backups.deleted", instance_id=instance_id, filename=filename)
    return {"deleted": True}
