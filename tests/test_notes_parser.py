"""Parser tests — frontmatter, wikilinks, tags, title derivation.

Pure-function tests, no fixtures required.
"""

from backend.modules.notes.parser import (
    extract_tags,
    extract_wikilinks,
    parse_frontmatter,
    parse_note,
)


class TestFrontmatter:
    def test_none_when_missing(self):
        fm, body = parse_frontmatter("# just content\n\nhello")
        assert fm == {}
        assert body.startswith("# just content")

    def test_simple_kv(self):
        text = "---\ntitle: Hello World\nauthor: The maintainer\n---\n# body\n"
        fm, body = parse_frontmatter(text)
        assert fm == {"title": "Hello World", "author": "The maintainer"}
        assert body == "# body\n"

    def test_list_form(self):
        text = '---\ntags: [ops, "on-call", alerts]\n---\n'
        fm, _ = parse_frontmatter(text)
        assert fm["tags"] == ["ops", "on-call", "alerts"]

    def test_boolean_and_number(self):
        text = "---\npublished: true\ncount: 42\nratio: 0.5\n---\n"
        fm, _ = parse_frontmatter(text)
        assert fm["published"] is True
        assert fm["count"] == 42
        assert fm["ratio"] == 0.5

    def test_quoted_string_keeps_internal_colons(self):
        text = '---\ntitle: "Incident: 2026-03-01 outage"\n---\n'
        fm, _ = parse_frontmatter(text)
        assert fm["title"] == "Incident: 2026-03-01 outage"


class TestWikilinks:
    def test_simple(self):
        assert extract_wikilinks("see [[Other Note]] please") == ["Other Note"]

    def test_alias_and_heading(self):
        text = "[[Target|shown]] and [[Doc#sec]] and [[folder/Deep|d]]"
        assert extract_wikilinks(text) == ["Target", "Doc", "Deep"]

    def test_skips_code(self):
        text = "outside [[X]]\n```\n[[not-a-link]]\n```\ninline `[[neither]]` still [[Y]]"
        assert extract_wikilinks(text) == ["X", "Y"]

    def test_empty_target_ignored(self):
        assert extract_wikilinks("[[]] [[ ]] done") == []


class TestTags:
    def test_inline(self):
        assert extract_tags("intro #alpha and #beta-two here") == ["alpha", "beta-two"]

    def test_dedupe_case_insensitive(self):
        assert extract_tags("#Foo #foo #FOO") == ["foo"]

    def test_skips_code(self):
        assert extract_tags("outside #ok `inline #skip` ```\n#also-skip\n```") == ["ok"]

    def test_urls_not_tags(self):
        # A bare `#anchor` mid-URL shouldn't be extracted because the regex
        # only matches # after whitespace or line start. "https://x#frag" has
        # no whitespace before #.
        assert extract_tags("see https://x.com#anchor") == []


class TestParseNote:
    def test_merges_frontmatter_and_inline_tags(self):
        text = "---\ntags: [alpha, beta]\n---\n#gamma body"
        n = parse_note(text)
        assert n.tags == ["alpha", "beta", "gamma"]

    def test_title_precedence_frontmatter_first(self):
        text = "---\ntitle: FM Title\n---\n# Heading Title\nbody"
        n = parse_note(text)
        assert n.title == "FM Title"

    def test_title_falls_back_to_h1(self):
        text = "# Heading Title\nbody"
        n = parse_note(text)
        assert n.title == "Heading Title"

    def test_title_falls_back_to_filename(self):
        text = "body without heading"
        n = parse_note(text, filename_hint="my-note")
        assert n.title == "my-note"

    def test_roundtrip_with_links(self):
        text = "---\ntitle: Ops\ntags: [ops]\n---\n\n# Ops\n\nSee [[Runbook]] and [[Deploy]]."
        n = parse_note(text)
        assert n.title == "Ops"
        assert n.tags == ["ops"]
        assert n.links == ["Runbook", "Deploy"]
