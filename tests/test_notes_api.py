"""End-to-end tests for the notes vault module.

Uses the existing tmp_data_dir + client fixtures from conftest. VAULT_DIR is
repointed per-test so the markdown stays isolated; the index lives in the
test database, which the test_db fixture truncates between tests.
"""

from unittest.mock import patch

import pytest

pytestmark = pytest.mark.usefixtures("install_admin_client")


@pytest.fixture()
def notes_dirs(tmp_data_dir):
    """Point VAULT_DIR into the per-test temp data dir."""
    from backend.modules.notes import storage

    vault = tmp_data_dir / "notes"

    with patch.object(storage, "VAULT_DIR", vault):
        yield vault


@pytest.mark.asyncio
async def test_write_read_roundtrip(client, notes_dirs):
    r = await client.put("/api/notes/user/hello.md", json={"content": "# Hello\n\nWorld"})
    assert r.status_code == 200
    body = r.json()
    assert body["path"] == "user/hello.md"
    assert body["title"] == "Hello"
    assert body["tags"] == []

    r = await client.get("/api/notes/user/hello.md")
    assert r.status_code == 200
    assert r.json()["content"].startswith("# Hello")


@pytest.mark.asyncio
async def test_write_extracts_tags_and_links(client, notes_dirs):
    content = (
        "---\ntags: [ops]\n---\n\n"
        "# Runbook\n\nSee [[Other Note]] and #on-call for context."
    )
    r = await client.put("/api/notes/user/runbook.md", json={"content": content})
    assert r.status_code == 200
    body = r.json()
    assert body["title"] == "Runbook"
    assert set(body["tags"]) == {"ops", "on-call"}
    assert body["links"] == ["Other Note"]


@pytest.mark.asyncio
async def test_search_by_query(client, notes_dirs):
    await client.put("/api/notes/user/a.md", json={"content": "alpha text here"})
    await client.put("/api/notes/user/b.md", json={"content": "beta beta beta"})
    await client.put("/api/notes/user/c.md", json={"content": "no relevant words"})

    r = await client.get("/api/notes/search", params={"q": "alpha"})
    paths = [x["path"] for x in r.json()["results"]]
    assert "user/a.md" in paths
    assert "user/c.md" not in paths


@pytest.mark.asyncio
async def test_search_by_tag(client, notes_dirs):
    await client.put(
        "/api/notes/user/x.md", json={"content": "---\ntags: [ops]\n---\n\ncontent"}
    )
    await client.put(
        "/api/notes/user/y.md", json={"content": "---\ntags: [personal]\n---\n\ncontent"}
    )
    r = await client.get("/api/notes/search", params={"q": "", "tag": "ops"})
    paths = [x["path"] for x in r.json()["results"]]
    assert paths == ["user/x.md"]


@pytest.mark.asyncio
async def test_backlinks(client, notes_dirs):
    await client.put("/api/notes/user/target.md", json={"content": "# Target"})
    await client.put(
        "/api/notes/user/source1.md",
        json={"content": "refers to [[Target]] here"},
    )
    await client.put(
        "/api/notes/user/source2.md",
        json={"content": "nothing here"},
    )
    r = await client.get("/api/notes/user/target.md/backlinks")
    paths = [b["path"] for b in r.json()["backlinks"]]
    assert "user/source1.md" in paths
    assert "user/source2.md" not in paths


@pytest.mark.asyncio
async def test_append(client, notes_dirs):
    await client.put("/api/notes/agent/scratch.md", json={"content": "first line"})
    await client.post("/api/notes/agent/scratch.md/append", json={"content": "second line"})
    r = await client.get("/api/notes/agent/scratch.md")
    assert r.json()["content"] == "first line\nsecond line"


@pytest.mark.asyncio
async def test_archive_removes_from_index_but_keeps_file(client, notes_dirs):
    await client.put("/api/notes/user/doomed.md", json={"content": "# Doomed"})
    r = await client.delete("/api/notes/user/doomed.md")
    assert r.status_code == 200
    assert r.json()["archived_to"].startswith(".archive/")

    # Gone from search
    r = await client.get("/api/notes/search", params={"q": "Doomed"})
    assert not any(x["path"] == "user/doomed.md" for x in r.json()["results"])

    # GET returns 404 for live path
    r = await client.get("/api/notes/user/doomed.md")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_rejects_path_traversal(client, notes_dirs):
    # httpx normalizes `../` in the request path, so simulate traversal via
    # URL-encoded backslash + an embedded .. segment that survives routing.
    r = await client.put("/api/notes/user/%2E%2E/evil.md", json={"content": "nope"})
    assert r.status_code == 400

    # And by the backslash path — validator rejects Windows-style separators.
    r = await client.put("/api/notes/user/foo\\bar.md", json={"content": "nope"})
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_tree_includes_files_inside_dirs(client, notes_dirs):
    """Regression: terminal directory nodes must have `children: []` so later
    entries can be appended. Earlier bug crashed the tree endpoint with
    KeyError whenever a seeded dir (user/, agent/, etc.) later got a file.
    """
    await client.put("/api/notes/user/inside.md", json={"content": "body"})
    r = await client.get("/api/notes/tree")
    assert r.status_code == 200
    tree = r.json()
    user_node = next(c for c in tree["children"] if c["name"] == "user")
    assert user_node["type"] == "dir"
    file_names = {c["name"] for c in user_node.get("children", [])}
    assert "inside.md" in file_names


@pytest.mark.asyncio
async def test_tag_list(client, notes_dirs):
    await client.put(
        "/api/notes/user/a.md",
        json={"content": "---\ntags: [ops, oncall]\n---\n"},
    )
    await client.put(
        "/api/notes/user/b.md",
        json={"content": "---\ntags: [ops]\n---\n"},
    )
    r = await client.get("/api/notes/tags")
    counts = {t["tag"]: t["count"] for t in r.json()["tags"]}
    assert counts == {"ops": 2, "oncall": 1}


# -- Full-text search behaviour after the move from FTS5 to tsvector --------


@pytest.mark.asyncio
async def test_search_matches_a_prefix(client, notes_dirs):
    """FTS5 queried bare terms as `term*`; the tsquery build keeps that."""
    await client.put("/api/notes/user/a.md", json={"content": "deployment workflow notes"})
    await client.put("/api/notes/user/b.md", json={"content": "unrelated content"})

    r = await client.get("/api/notes/search", params={"q": "workfl"})
    paths = [x["path"] for x in r.json()["results"]]
    assert paths == ["user/a.md"]


@pytest.mark.asyncio
async def test_search_matches_a_stemmed_word(client, notes_dirs):
    await client.put("/api/notes/user/a.md", json={"content": "the runner is running runs"})

    r = await client.get("/api/notes/search", params={"q": "run"})
    assert [x["path"] for x in r.json()["results"]] == ["user/a.md"]


@pytest.mark.asyncio
async def test_search_highlights_the_match(client, notes_dirs):
    await client.put(
        "/api/notes/user/a.md",
        json={"content": "one two three quarantine four five six seven eight"},
    )
    r = await client.get("/api/notes/search", params={"q": "quarantine"})
    snippet = r.json()["results"][0]["snippet"]
    assert "<mark>" in snippet and "</mark>" in snippet


@pytest.mark.asyncio
async def test_search_ranks_a_title_hit_above_a_body_hit(client, notes_dirs):
    await client.put("/api/notes/user/body.md", json={"content": "# Other\n\nkubernetes"})
    await client.put("/api/notes/user/title.md", json={"content": "# Kubernetes\n\nother"})

    r = await client.get("/api/notes/search", params={"q": "kubernetes"})
    paths = [x["path"] for x in r.json()["results"]]
    assert paths[0] == "user/title.md", "title is weighted above body"


@pytest.mark.asyncio
async def test_search_accepts_a_quoted_phrase(client, notes_dirs):
    await client.put("/api/notes/user/a.md", json={"content": "release the build agent"})
    await client.put("/api/notes/user/b.md", json={"content": "agent then release"})

    r = await client.get("/api/notes/search", params={"q": '"release the build"'})
    assert [x["path"] for x in r.json()["results"]] == ["user/a.md"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "q",
    ["AND", "&|!", '"unbalanced', "foo)(bar", "*", "!!!", "a & b"],
)
async def test_operator_shaped_input_does_not_error(client, notes_dirs, q):
    """tsquery is strict; malformed input must be a bad result, not a 500."""
    await client.put("/api/notes/user/a.md", json={"content": "some content"})

    r = await client.get("/api/notes/search", params={"q": q})
    assert r.status_code == 200
    assert isinstance(r.json()["results"], list)


@pytest.mark.asyncio
async def test_search_combines_query_and_tag(client, notes_dirs):
    await client.put(
        "/api/notes/user/x.md",
        json={"content": "---\ntags: [ops]\n---\n\nincident postmortem"},
    )
    await client.put(
        "/api/notes/user/y.md",
        json={"content": "---\ntags: [personal]\n---\n\nincident postmortem"},
    )
    r = await client.get("/api/notes/search", params={"q": "postmortem", "tag": "ops"})
    assert [x["path"] for x in r.json()["results"]] == ["user/x.md"]


@pytest.mark.asyncio
async def test_reindexing_a_note_replaces_its_old_text(client, notes_dirs):
    """The upsert must not leave the previous body searchable."""
    await client.put("/api/notes/user/a.md", json={"content": "aardvark"})
    await client.put("/api/notes/user/a.md", json={"content": "buffalo"})

    gone = await client.get("/api/notes/search", params={"q": "aardvark"})
    assert gone.json()["results"] == []
    found = await client.get("/api/notes/search", params={"q": "buffalo"})
    assert [x["path"] for x in found.json()["results"]] == ["user/a.md"]
