"""Enterprise stack: the proxy refuses the first-run setup calls of n8n and Infisical."""

import re
from pathlib import Path

import yaml

STACK = Path(__file__).resolve().parent.parent / "deploy" / "enterprise-stack"


def _site(host: str) -> str:
    """Body of the Caddyfile site block for `<host>.{$STACK_DOMAIN}`."""
    text = (STACK / "caddy" / "Caddyfile").read_text(encoding="utf-8")
    m = re.search(rf"^{host}\.\{{\$STACK_DOMAIN\}} \{{\n(.*?)^\}}", text, re.S | re.M)
    assert m, f"no site block for {host}"
    return m.group(1)


def _refused(block: str) -> list[str]:
    """Path patterns of the `@setup` matcher, when the block answers it with 403 ahead of any proxying."""
    m = re.search(r"^\t@setup path (.+)$", block, re.M)
    assert m, "no @setup matcher"
    assert "\trespond @setup 403\n" in block
    assert block.index("respond @setup 403") < block.index("reverse_proxy")
    return m.group(1).split()


def test_n8n_owner_setup_is_refused_at_the_proxy():
    assert _refused(_site("n8n")) == ["/rest/owner/setup*"]


def test_infisical_admin_creation_is_refused_at_the_proxy():
    assert _refused(_site("vault")) == ["/api/v1/admin/signup*", "/api/v1/admin/bootstrap*"]


def test_bootstrap_does_not_go_through_the_proxy():
    """The bootstrap makes the same calls, so it has to reach both services on the app network."""
    compose = yaml.safe_load((STACK / "compose.yaml").read_text(encoding="utf-8"))
    env = compose["services"]["stack-bootstrap"]["environment"]
    assert env["N8N_URL"] == "http://n8n-main:5678"
    assert env["INFISICAL_URL"] == "http://infisical:8080"
    script = (STACK / "scripts" / "bootstrap.py").read_text(encoding="utf-8")
    assert 'f"{N8N}/rest/owner/setup"' in script and 'f"{INF}/api/v1/admin/bootstrap"' in script
