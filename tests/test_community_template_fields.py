"""Community templates: a field id or type the deploy form cannot render skips the whole file."""

import json

import pytest

from backend.modules.docker_mgr import templates


def _template(field: dict) -> dict:
    return {"id": "demo", "name": "Demo", "image": "docker.io/library/nginx:1.27", "fields": [field]}


@pytest.fixture
def community(tmp_path, monkeypatch):
    monkeypatch.setattr(templates, "COMMUNITY_TEMPLATE_DIR", tmp_path)

    def load(field: dict) -> list:
        (tmp_path / "demo.json").write_text(json.dumps(_template(field)), encoding="utf-8")
        return templates.load_community_templates()

    return load


@pytest.mark.parametrize("ftype", templates.FIELD_TYPES)
def test_known_types_load(community, ftype):
    field = {"id": "api_key", "type": ftype}
    if ftype == "select":
        field["options"] = ["a", "b"]
    loaded = community(field)
    assert [f.type for f in loaded[0].fields] == [ftype]


def test_type_defaults_to_text(community):
    assert community({"id": "name"})[0].fields[0].type == "text"


@pytest.mark.parametrize(
    "ftype",
    ['text" autofocus onfocus="alert(1)', "checkbox", "TEXT", "", None, 7, ["text"]],
)
def test_unknown_type_skips_the_template(community, ftype):
    assert community({"id": "name", "type": ftype}) == []


@pytest.mark.parametrize(
    "fid",
    ['x" onmouseover="alert(1)', "<img src=x>", "a b", "1abc", "", "a" * 65, None, 5],
)
def test_bad_field_id_skips_the_template(community, fid):
    assert community({"id": fid, "type": "text"}) == []


def test_builtin_fields_fit_the_same_rules():
    for t in templates.TEMPLATES_BY_ID.values():
        for f in t.fields:
            assert f.type in templates.FIELD_TYPES, (t.id, f.id, f.type)
            assert templates._FIELD_ID.fullmatch(f.id), (t.id, f.id)
