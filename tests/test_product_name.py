"""Strings users and third parties see carry the product name, n8n Agency.

The scan at the bottom fails when "AgeniusDesk" appears in a string a user, a log
reader or a third party can see. Identifiers that keep the old name are listed in
STAYS, with the same list in docs/architecture.md.
"""

import ast
import pathlib
import re

import httpx
import pytest
import respx

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_fastapi_titles_are_the_product_name():
    from backend.main import app

    assert app.title == "n8n Agency"
    source = (ROOT / "backend/main.py").read_text(encoding="utf-8")
    assert 'title="n8n Agency Public API"' in source


@respx.mock
async def test_lifecycle_fetch_sends_the_product_user_agent():
    from backend.modules.llm_cost.lifecycle import catalog

    route = respx.get("https://feeds.test/x.json").mock(return_value=httpx.Response(200, json=[]))
    assert await catalog.fetch_json("https://feeds.test/x.json") == []
    assert route.calls.last.request.headers["User-Agent"] == "n8n-agency-lifecycle/1"


def test_llm_provider_headers_name_the_product():
    from backend.modules.langgraph_agent import runner

    assert runner.OPENROUTER_HEADERS["X-Title"] == "n8n Agency Agents"
    titles = []
    for rel in ("backend/modules/assistant/providers.py", "backend/modules/assistant/completion.py",
                "modules/youtube-research/llm.py"):
        titles += re.findall(r'"X-Title": "([^"]+)"', (ROOT / rel).read_text(encoding="utf-8"))
    assert sorted(titles) == ["n8n Agency", "n8n Agency", "n8n Agency Module Bridge", "n8n Agency YouTube Research"]


def test_agent_kickoff_and_n8n_labels_name_the_product():
    from backend import n8n_keys
    from backend.modules.langgraph_agent import registry

    assert n8n_keys.DEFAULT_LABEL == "n8n Agency"
    triage = registry.get_agent("error-triage")
    assert triage.kickoff(7, "") == "Triage n8n Agency error id 7."


# ── No new user-visible "AgeniusDesk" ────────────────────────────────────────

# Identifiers that keep the old name. Renaming one breaks stored data, a running
# deployment or a published address.
STAYS = [
    r"Global Error Handler (?:→|&rarr;) AgeniusDesk",       # workflow name installed on n8n
    r"(?:window\.)?AgeniusDesk\??\.\w+", r"window\.AgeniusDesk\b",  # module bridge object
    r"AgeniusDesk CE",                                        # the upstream product
    r'"author": "AgeniusDesk"',                               # manifest attribution, not shown
    r"ageniusdesk\.",                                         # container and Kubernetes labels, domains
    r"ageniusdesk:",                                          # browser storage keys
    r"ageniusdesk-(?:dashboard|agent\.py|community-modules|ce)\b",  # MCP server, hook file, repos
    r"joelemieux66/n8n-agency",                              # GitHub URLs
    r"\b[A-Z_]*AGENIUSDESK[A-Z_]*\b",                         # env names
]
_STAYS = re.compile("|".join(STAYS))

# file -> whole strings that are an identifier by themselves.
WHOLE_STRING_IDS = {
    "backend/modules/k8s_mgr/k8s_secrets.py": {"ageniusdesk"},      # managed-by label value
    "backend/modules/k8s_mgr/sandbox_values.py": {"ageniusdesk"},
    "backend/modules/k8s_mgr/sandbox_tls.py": {"ageniusdesk"},
    "backend/modules/vault/client.py": {"ageniusdesk"},             # vault device label
    "backend/modules/agents/runtime/agd_runtime/databases.py": {"ageniusdesk"},  # example database role
}

SCAN_ROOTS = ("backend", "frontend", "modules", "install", "deploy")
SKIP_PARTS = {"_vendor", "tests", "__pycache__", "node_modules", "vs", "fonts", "brand"}
TEXT_SUFFIXES = {".js", ".mjs", ".html", ".css", ".json", ".yaml", ".yml", ".sh", ".ps1", ".toml", ".tpl", ".txt"}
COMMENT_STARTS = ("//", "*", "/*", "#", "<!--", "{{/*", "{{- /*")


def _left_over(text: str) -> bool:
    return "ageniusdesk" in _STAYS.sub("", text).lower()


def _python_hits(path: pathlib.Path, rel: str) -> list[str]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    skip = None
    first = tree.body[0] if tree.body else None
    # A module docstring is internal unless the file prints it as its --help text.
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and "__doc__" not in source:
        skip = first.value
    whole = WHOLE_STRING_IDS.get(rel, set())
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node is not skip:
            if node.value not in whole and _left_over(node.value):
                hits.append(f"{rel}:{node.lineno}: {node.value.strip()[:90]!r}")
    return hits


def _text_hits(path: pathlib.Path, rel: str) -> list[str]:
    hits = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip().startswith(COMMENT_STARTS):
            continue
        if _left_over(line):
            hits.append(f"{rel}:{n}: {line.strip()[:90]!r}")
    return hits


def _files():
    for root in SCAN_ROOTS:
        for path in sorted((ROOT / root).rglob("*")):
            if not path.is_file() or SKIP_PARTS & set(path.parts) or path.name.startswith(".env"):
                continue
            if path.suffix == ".py" or path.suffix in TEXT_SUFFIXES:
                yield path


def test_no_user_visible_string_carries_the_old_name():
    hits = []
    for path in _files():
        rel = path.relative_to(ROOT).as_posix()
        try:
            hits += _python_hits(path, rel) if path.suffix == ".py" else _text_hits(path, rel)
        except UnicodeDecodeError:
            continue
    assert not hits, (
        'A visible string says "AgeniusDesk". Write "n8n Agency", or add the identifier to STAYS '
        "(and to the list in docs/architecture.md) with the reason:\n" + "\n".join(hits))


@pytest.mark.parametrize("text,visible", [
    ("Open in AgeniusDesk", True),
    ("You are an agent inside AgeniusDesk.", True),
    ("pip install 'ageniusdesk[assistant]'", True),
    ("Global Error Handler → AgeniusDesk", False),
    ("window.AgeniusDesk?.notify('Saved')", False),
    ('{"ageniusdesk.managed": "true"}', False),
    ("const KEY = 'ageniusdesk:errors_view';", False),
    ("https://github.com/joelemieux66/n8n-agency/tree/main/docs", False),
    ("Set the `AGENIUSDESK_URL` environment variable", False),
    ("Open in n8n Agency", False),
])
def test_the_scan_tells_a_visible_string_from_an_identifier(text, visible):
    assert _left_over(text) is visible
