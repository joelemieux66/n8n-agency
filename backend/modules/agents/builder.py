"""Agent Builder — file management, built-in workflow environments, and AI assist."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from backend.model_defaults import CLAUDE_DEFAULT, CLAUDE_FAST, PYDANTIC_AI_FAST

AGENTS_DIR = Path("data/agents")
_SAFE_NAME = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")

# __MODEL__ becomes the default Pydantic AI model string.
_TEMPLATE_SOURCES: dict[str, str] = {
    "blank": '''\
from pydantic_ai import Agent

agent = Agent(
    "__MODEL__",
    system_prompt="You are a helpful assistant.",
)
''',
    "tools": '''\
from pydantic_ai import Agent
import httpx

agent = Agent(
    "__MODEL__",
    system_prompt="You are an n8n Agency operations analyst.",
)

@agent.tool_plain
async def get_status() -> str:
    """Get n8n Agency status and n8n instance info."""
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get("http://localhost:3000/api/status")
        return r.text

@agent.tool_plain
async def get_recent_errors() -> str:
    """Get the 10 most recent workflow errors."""
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get("http://localhost:3000/api/errors?limit=10")
        return r.text
''',
    "vault": '''\
import os
import httpx
from pydantic_ai import Agent

# Vault credentials injected at run time via environment
_VAULT_URL   = os.environ.get("AGD_VAULT_URL", "http://vault:14321")
_VAULT_TOKEN = os.environ.get("AGD_VAULT_TOKEN", "")
_VAULT_ID    = os.environ.get("AGD_VAULT_ID", "")

async def _fetch_cred(name: str) -> str:
    async with httpx.AsyncClient(timeout=5) as c:
        r = await c.get(
            f"{_VAULT_URL}/v1/credentials/{name}",
            params={"vault_id": _VAULT_ID},
            headers={"Authorization": f"Bearer {_VAULT_TOKEN}"},
        )
        r.raise_for_status()
        return r.json()["value"]

agent = Agent(
    "__MODEL__",
    system_prompt="You are a helpful assistant with access to vault credentials.",
)

@agent.tool_plain
async def get_vault_credential(name: str) -> str:
    """Fetch a named credential from the Agent Vault."""
    return await _fetch_cred(name)
''',
}

TEMPLATES: dict[str, str] = {k: v.replace("__MODEL__", PYDANTIC_AI_FAST) for k, v in _TEMPLATE_SOURCES.items()}

SYSTEM_PROMPT = (
    "You are an expert at writing Pydantic AI agents for n8n Agency, an n8n automation dashboard. "
    f"Agents use pydantic_ai.Agent with anthropic models ({CLAUDE_FAST} for speed, {CLAUDE_DEFAULT} for quality). "
    "Tools are defined with @agent.tool_plain (async, no ctx) or @agent.tool (async, RunContext[Deps] arg). "
    "The module must define a top-level `agent` variable. n8n Agency runs in Docker so localhost:3000 "
    "reaches the dashboard API. Keep replies concise, show working code."
)


# ── File operations ─────────────────────────────────────────────────────────

def _ensure_dir() -> None:
    AGENTS_DIR.mkdir(parents=True, exist_ok=True)


def list_agent_files() -> list[str]:
    _ensure_dir()
    return sorted(p.stem for p in AGENTS_DIR.glob("*.py"))


def read_agent_file(name: str) -> str:
    if not _SAFE_NAME.match(name):
        raise ValueError("invalid filename")
    path = AGENTS_DIR / f"{name}.py"
    if not path.exists():
        raise FileNotFoundError(name)
    return path.read_text(encoding="utf-8")


def save_agent_file(name: str, code: str) -> None:
    if not _SAFE_NAME.match(name):
        raise ValueError("invalid filename")
    _ensure_dir()
    (AGENTS_DIR / f"{name}.py").write_text(code, encoding="utf-8")


def delete_agent_file(name: str) -> None:
    if not _SAFE_NAME.match(name):
        raise ValueError("invalid filename")
    path = AGENTS_DIR / f"{name}.py"
    if not path.exists():
        raise FileNotFoundError(name)
    path.unlink()


def read_agent_metadata(name: str) -> dict[str, str]:
    """Parse # name: / # description: / # prompt: comments from the first lines."""
    try:
        code = read_agent_file(name)
    except Exception:
        return {}
    meta: dict[str, str] = {}
    for line in code.splitlines():
        line = line.strip()
        if not line.startswith("#"):
            break
        for key in ("name", "description", "prompt"):
            prefix = f"# {key}:"
            if line.lower().startswith(prefix):
                meta[key] = line[len(prefix):].strip()
    return meta


# ── Subprocess execution ────────────────────────────────────────────────────

# Env var each provider SDK reads its key from. The value is a placeholder:
# the SDKs refuse to construct a client without one, and the Vault proxy
# overwrites the credential header at egress, so no real key is needed.
SDK_ENV_FOR_ALIAS: dict[str, str] = {
    "anthropic_api_key": "ANTHROPIC_API_KEY",
    "openai_api_key": "OPENAI_API_KEY",
    "openrouter_api_key": "OPENROUTER_API_KEY",
    "qdrant_api_key": "QDRANT_API_KEY",
    "ollama_api_key": "OLLAMA_API_KEY",
}
SDK_KEY_PLACEHOLDER = "agd-vault-brokered"

# The four CA-trust variables agent-vault's own `run` sets for a child.
_CA_TRUST_VARS = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS")


def sdk_placeholder_env(allowed_secrets: list[str] | None) -> dict[str, str]:
    """Placeholder SDK key env for each allowed alias. Never a real value."""
    return {SDK_ENV_FOR_ALIAS.get(a, a.upper()): SDK_KEY_PLACEHOLDER for a in (allowed_secrets or [])}


async def _vault_ca_path(vault_client: Any) -> str:
    """Path of the proxy CA file, refreshed from the vault. Raises VaultUnavailable."""
    return str(await vault_client.ensure_ca_file())


def _build_subprocess_env(
    contract: Any,
    run_id: str,
    scope_token: str,
    *,
    ca_path: str = "",
    resolved_bindings: dict | None = None,
    grant_token: str = "",
    grant_url: str = "",
) -> dict[str, str]:
    """Construct subprocess env from scratch — no os.environ.copy().

    This is the Vault boundary's load-bearing line: inheriting parent env
    is the easiest way to leak a key the operator set in their shell.

    Egress: HTTPS_PROXY points at the Vault MITM proxy with the run's scope
    token as proxy auth, and the CA-trust variables point at the proxy's
    root CA. Provider credentials are injected by the proxy; the child
    only gets placeholder SDK keys (see sdk_placeholder_env).

    When `resolved_bindings` is provided (D1 mode), the shim's PYTHONPATH
    is prepended with the agd_runtime package directory, and the following
    extra vars are injected:
      AGD_BINDINGS_JSON      — JSON-encoded ResolvedBindings (no secret values)
      AGD_VAULT_GRANT_TOKEN  — scoped capability token minted for this run
      AGD_VAULT_GRANT_URL    — endpoint the shim GETs to resolve a secret by alias
      AGD_AGENT_RUN_ID       — run_id for the grant audit trail

    When `AGD_AGENT_BINDINGS_ENABLED=false` is set in the host env, bindings
    injection is suppressed for rollback (spec §11.4).
    """
    import json as _json

    from backend.config import settings
    from backend.modules.vault.client import scoped_proxy_url

    vault_proxy: str = settings.vault_proxy_url or ""
    artifact_dir = str(contract.resolved_artifact_dir())
    env: dict[str, str] = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        # vault:14322 is an HTTPS MITM (CONNECT) proxy. HTTP_PROXY is deliberately
        # unset: plain http:// through it is a dead end (same as agent-vault run).
        "HTTPS_PROXY": scoped_proxy_url(vault_proxy, scope_token) if vault_proxy else "",
        "NO_PROXY": "127.0.0.1,localhost",
        "NODE_USE_ENV_PROXY": "1",
        "AGD_SCOPE_TOKEN": scope_token,
        "AGD_AGENT_ID": run_id,
        "AGD_ARTIFACT_DIR": artifact_dir,
    }
    if ca_path:
        for var in _CA_TRUST_VARS:
            env[var] = ca_path
    env.update(sdk_placeholder_env(getattr(contract, "allowed_secrets", None)))

    # Always include /app (repo root) so agent subprocesses can `import backend`.
    app_root = str(Path(__file__).resolve().parent.parent.parent.parent)
    pythonpath = os.environ.get("PYTHONPATH", "")
    base_pythonpath = f"{app_root}{os.pathsep}{pythonpath}" if pythonpath else app_root

    bindings_enabled = os.environ.get("AGD_AGENT_BINDINGS_ENABLED", "true").lower() != "false"
    if bindings_enabled and resolved_bindings is not None:
        # Inject the runtime shim's directory before the existing PYTHONPATH so
        # `from agd_runtime import agd` resolves without the caller having to
        # install anything.
        try:
            from backend.modules.agents.runtime import AGENTS_RUNTIME_DIR
            runtime_path = str(AGENTS_RUNTIME_DIR)
        except Exception:
            runtime_path = str(
                Path(__file__).parent / "runtime"
            )
        env["PYTHONPATH"] = f"{runtime_path}{os.pathsep}{base_pythonpath}"

        env["AGD_BINDINGS_JSON"] = _json.dumps(resolved_bindings)
        env["AGD_AGENT_RUN_ID"] = run_id
        if grant_token:
            env["AGD_VAULT_GRANT_TOKEN"] = grant_token
        if grant_url:
            env["AGD_VAULT_GRANT_URL"] = grant_url
    else:
        env["PYTHONPATH"] = base_pythonpath

    return env


# ── AI assist ───────────────────────────────────────────────────────────────

async def ai_assist(code: str, question: str) -> str:
    """Ask Claude to help write/debug agent code. Returns the assistant reply."""
    try:
        from backend.config import _resolve_secret_ref
        api_key = _resolve_secret_ref("ANTHROPIC_KEY")
        if not api_key or api_key == "ANTHROPIC_KEY":
            return "Anthropic API key not configured — add ANTHROPIC_KEY in Secrets."
    except Exception:
        return "Could not resolve API key."

    try:
        import anthropic

        from backend.modules.assistant.providers import _anthropic_answer, _anthropic_payload

        client = anthropic.AsyncAnthropic(api_key=api_key)
        messages = [{
            "role": "user",
            "content": f"Current agent code:\n```python\n{code}\n```\n\n{question}",
        }]
        # Same request shape as the assistant's Anthropic path, from the capability table.
        response = await client.messages.create(**_anthropic_payload(CLAUDE_FAST, SYSTEM_PROMPT, messages, []))
        return _anthropic_answer(response.model_dump())["response"]
    except Exception as exc:
        return f"AI assist error: {exc}"
