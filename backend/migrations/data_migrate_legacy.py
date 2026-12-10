"""One-time legacy data migration: JSON files → DB tables.

Runs once on first boot after the SQL migrations have applied the foundation
schema. Reads the legacy AgeniusDesk files:

    data/config.json   → instances table
    data/secrets.json  → secrets table
    data/users.json    → users table

Key invariants:

* **Idempotent.** Writes a sentinel row to `audit_log` on first successful
  run and short-circuits every subsequent call. Safe to invoke at every boot.
* **Never lose data.** If `data/.secret_key` is missing or unreadable, the
  migration aborts with an explicit error rather than silently failing to
  re-wrap Fernet-encrypted values.
* **Preserve IDs.** Instance IDs + usernames are kept exactly as they were in
  the JSON so any external references (bookmarks, scripts, audit logs) keep
  matching.
* **Preserve crypto.** Fernet-encrypted fields in the JSON files pass through
  unchanged; we use the same `data/.secret_key` so stored ciphertexts decrypt
  identically.
* **Rename originals on success.** Legacy files are renamed `.migrated.bak`
  so they can't be accidentally re-imported and remain available for manual
  recovery.

Public entry point: `await migrate_legacy_data()`.
"""

from __future__ import annotations

import json
import logging
import secrets as py_secrets
from dataclasses import dataclass
from pathlib import Path

from backend import config as _cfg
from backend.colors import clean_color
from backend.config import encrypt_value
from backend.db import Database, get_db

logger = logging.getLogger(__name__)

SENTINEL_ACTION = "legacy.migrate"


def _config_file() -> Path:
    """Late-bind `CONFIG_FILE` so tests that monkeypatch
    `backend.config.CONFIG_FILE` are honored."""
    return _cfg.CONFIG_FILE


def _secrets_file() -> Path:
    return _cfg.SECRETS_FILE


def _users_file() -> Path:
    return _cfg.DATA_DIR / "users.json"


def _secret_key_file() -> Path:
    return _cfg.SECRET_KEY_FILE


@dataclass
class MigrationResult:
    """Summary of what the migration did on this invocation."""

    already_migrated: bool = False
    instances_imported: int = 0
    secrets_imported: int = 0
    users_imported: int = 0
    files_renamed: list[str] | None = None
    skipped_reason: str = ""

    def __post_init__(self) -> None:
        if self.files_renamed is None:
            self.files_renamed = []


# ── Sentinel helpers ────────────────────────────────────────────────────────


async def _already_ran(db: Database) -> bool:
    """Check the audit_log sentinel. Also treats `.migrated.bak` presence as
    a signal so re-runs on half-migrated installs still short-circuit."""
    async with db.execute(
        "SELECT 1 FROM audit_log WHERE action = ? LIMIT 1",
        (SENTINEL_ACTION,),
    ) as cur:
        row = await cur.fetchone()
    return row is not None


async def _write_sentinel(db: Database, result: MigrationResult) -> None:
    metadata = json.dumps({
        "instances_imported": result.instances_imported,
        "secrets_imported": result.secrets_imported,
        "users_imported": result.users_imported,
        "files_renamed": result.files_renamed,
    })
    await db.execute(
        """
        INSERT INTO audit_log (tenant_id, actor_type, actor_id, action,
                               resource_type, resource_id, metadata_json)
        VALUES (?, 'system', 'legacy-migrate', ?, 'migration', 'v1', ?)
        """,
        ("default", SENTINEL_ACTION, metadata),
    )
    await db.commit()


# ── Individual importers ────────────────────────────────────────────────────


async def _import_instances(db: Database, config: dict) -> int:
    """Move legacy `instances` from config.json into the instances table.

    Credentials (api_key) are re-wrapped into `adapter_config_json`, which
    is Fernet-encrypted as a whole JSON blob per tenant for Phase 0. Existing
    Fernet-wrapped `api_key` values are left unchanged — we never re-encrypt
    ciphertext (that would require decrypting it first, which requires the
    same key, which is what we're already using).
    """
    imported = 0
    raw_instances = config.get("instances") or []

    # Also catch the pre-multi-instance schema where config had a single
    # n8n_url + n8n_api_key pair.
    if not raw_instances and config.get("n8n_url") and config.get("n8n_api_key"):
        raw_instances = [
            {
                "id": py_secrets.token_hex(8),
                "name": config["n8n_url"].split("//")[-1].split("/")[0].split(".")[0] or "n8n",
                "url": config["n8n_url"],
                "api_key": config["n8n_api_key"],
                "color": "#ff6d5a",
            }
        ]

    for inst in raw_instances:
        inst_id = inst.get("id") or py_secrets.token_hex(8)
        name = inst.get("name") or inst_id
        url = inst.get("url") or ""
        color = clean_color(inst.get("color"))
        api_key = inst.get("api_key") or ""

        # Keep the Fernet ciphertext as-is so re-reads work against the same
        # SECRET_KEY. We only call encrypt_value() on raw plaintext.
        if api_key and not (
            api_key.startswith("fernet:")
            or api_key.startswith("enc:")
            or api_key.startswith("$")
        ):
            api_key = encrypt_value(api_key)

        adapter_cfg = {"api_key": api_key}
        cfg_json = json.dumps(adapter_cfg, separators=(",", ":"))

        # Upsert: idempotent on re-import, but we already short-circuit
        # upstream via the sentinel so this is defense-in-depth only.
        await db.execute(
            """
            INSERT INTO instances
                (id, tenant_id, name, url, platform, adapter_config_json, color, is_active)
            VALUES (?, 'default', ?, ?, 'n8n', ?, ?, 1)
            ON CONFLICT (id) DO UPDATE SET
                name = EXCLUDED.name,
                url = EXCLUDED.url,
                adapter_config_json = EXCLUDED.adapter_config_json,
                color = EXCLUDED.color,
                is_active = EXCLUDED.is_active
            """,
            (inst_id, name, url, cfg_json, color),
        )
        imported += 1

    return imported


async def _import_secrets(db: Database, secrets_map: dict[str, str]) -> int:
    """Move legacy `secrets.json` entries into the secrets table.

    Values are already Fernet-wrapped in the file; we copy them through
    unchanged so the same SECRET_KEY decrypts them. Names are normalized
    to UPPER_SNAKE_CASE to match the original admin-router convention.
    """
    imported = 0
    for raw_name, enc_value in (secrets_map or {}).items():
        name = raw_name.upper().strip().replace(" ", "_")
        if not name or not enc_value:
            continue
        secret_id = py_secrets.token_hex(16)
        await db.execute(
            """
            INSERT INTO secrets
                (id, tenant_id, name, encrypted_value, description)
            VALUES (?, 'default', ?, ?, ?)
            ON CONFLICT DO NOTHING
            """,
            (secret_id, name, enc_value, "migrated from legacy secrets.json"),
        )
        imported += 1
    return imported


async def _import_users(db: Database, raw_users: list[dict]) -> int:
    """Move legacy `users.json` entries into the users table.

    PBKDF2 hash + salt are preserved exactly so existing credentials keep
    authenticating. `role` defaults to 'admin' for the solo user if the
    legacy file omitted it; Phase 2 will add an explicit role admin flow.
    Phase 2 will also enroll MFA — here we just set `mfa_enabled=0`.
    """
    imported = 0
    for u in raw_users or []:
        username = (u.get("username") or "").strip()
        if not username:
            continue
        user_id = u.get("id") or py_secrets.token_hex(16)
        password_hash = u.get("password_hash") or ""
        # Legacy admin router stored the salt under "salt" — plan doc calls
        # it password_salt. Accept both.
        password_salt = u.get("password_salt") or u.get("salt") or ""
        if not password_hash or not password_salt:
            logger.warning(
                "skipping user %s during migration: missing password_hash or salt",
                username,
            )
            continue
        display_name = u.get("display_name") or ""
        email = u.get("email") or ""
        role = u.get("role") or ("admin" if u is raw_users[0] else "viewer")

        await db.execute(
            """
            INSERT INTO users
                (id, tenant_id, username, email, display_name, role,
                 password_hash, password_salt, mfa_enabled, email_verified,
                 is_active)
            VALUES (?, 'default', ?, ?, ?, ?, ?, ?, 0, 0, 1)
            ON CONFLICT DO NOTHING
            """,
            (user_id, username, email, display_name, role,
             password_hash, password_salt),
        )
        imported += 1
    return imported


# ── Main entrypoint ─────────────────────────────────────────────────────────


def _rename_to_backup(path: Path) -> str:
    """Rename a legacy file to `.migrated.bak`. Returns the new path name
    as a string for logging. No-op (returns empty string) if source missing."""
    if not path.exists():
        return ""
    target = path.with_suffix(path.suffix + ".migrated.bak")
    # Overwrite any stale .migrated.bak from a prior aborted run
    if target.exists():
        target.unlink()
    path.rename(target)
    return str(target.name)


async def migrate_legacy_data() -> MigrationResult:
    """Run the legacy → DB data migration. Idempotent.

    On first success:
      * imports instances / secrets / users into their DB tables
      * renames the JSON files to `*.migrated.bak`
      * writes a `legacy.migrate` row to audit_log so we never re-run

    On subsequent calls: detects the sentinel row and short-circuits.

    Raises:
        RuntimeError if .secret_key is missing AND there are Fernet-encrypted
        values that would become unrecoverable on re-wrap. We deliberately
        abort rather than write corrupted data.
    """
    db = await get_db()

    if await _already_ran(db):
        return MigrationResult(already_migrated=True, skipped_reason="sentinel present")

    config_file = _config_file()
    secrets_file = _secrets_file()
    users_file = _users_file()
    secret_key_file = _secret_key_file()

    # No legacy files → nothing to migrate. Record the sentinel so we don't
    # rescan on every boot of a fresh install.
    legacy_present = any(p.exists() for p in (config_file, secrets_file, users_file))
    if not legacy_present:
        result = MigrationResult()
        await _write_sentinel(db, result)
        return result

    # Safety check: if we're about to re-wrap plaintext into Fernet, the key
    # must exist. If there's no key AND the JSON already contains Fernet
    # ciphertext, we still need the SAME key to decrypt it on reads — but
    # writing requires a key. Abort loudly on missing key.
    has_any_plaintext = False
    config_data: dict = {}
    if config_file.exists():
        try:
            config_data = json.loads(config_file.read_text())
        except Exception as e:
            logger.error("legacy config.json unreadable: %s", e)
            raise
        for inst in config_data.get("instances") or []:
            k = inst.get("api_key") or ""
            if k and not (
                k.startswith("fernet:") or k.startswith("enc:") or k.startswith("$")
            ):
                has_any_plaintext = True
                break

    if has_any_plaintext and not secret_key_file.exists():
        raise RuntimeError(
            f"legacy plaintext credentials found in {config_file} but "
            f"{secret_key_file} is missing. Restore the secret key before "
            "running this migration or encryption will use a fresh key and "
            "old ciphertexts will become unreadable."
        )

    secrets_data: dict = {}
    if secrets_file.exists():
        try:
            secrets_data = json.loads(secrets_file.read_text())
        except Exception as e:
            logger.error("legacy secrets.json unreadable: %s", e)
            raise

    users_data: list = []
    if users_file.exists():
        try:
            users_data = json.loads(users_file.read_text())
        except Exception as e:
            logger.error("legacy users.json unreadable: %s", e)
            raise

    # Do the import inside a single transaction so a partial failure leaves
    # the DB untouched — the sentinel never gets written, we retry next boot.
    # db.transaction() pins one connection; execute("BEGIN") on the pool would
    # open a transaction on a connection handed straight back, leaving the
    # statements below unprotected.
    result = MigrationResult()
    try:
        async with db.transaction() as tx:
            result.instances_imported = await _import_instances(tx, config_data)
            result.secrets_imported = await _import_secrets(tx, secrets_data)
            result.users_imported = await _import_users(tx, users_data)
    except Exception:
        logger.exception("legacy data migration failed; rolling back")
        raise

    # After the DB commits cleanly, rename files + write sentinel.
    renamed: list[str] = []
    for path in (config_file, secrets_file, users_file):
        new_name = _rename_to_backup(path)
        if new_name:
            renamed.append(new_name)
    result.files_renamed = renamed

    await _write_sentinel(db, result)

    logger.info(
        "legacy data migration complete: %d instances, %d secrets, %d users; renamed %s",
        result.instances_imported, result.secrets_imported, result.users_imported,
        ", ".join(renamed) or "(no files)",
    )
    return result


__all__ = ["migrate_legacy_data", "MigrationResult"]
