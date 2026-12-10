"""Bundle module unit tests — pure logic, no docker daemon required."""

from __future__ import annotations

import pytest

from backend.modules.docker_mgr.bundle import (
    BundleCycleError,
    BundleValidationError,
    ContainerSpec,
    bundle_labels,
    bundle_network_name,
    member_container_name,
    mint_bundle_id,
    normalise_build_result,
    parse_bundle_id,
    topological_sort,
    validate_bundle,
)

# ── normalise_build_result ───────────────────────────────────────────────────


def test_normalise_legacy_tuple_lifts_to_primary():
    legacy = ({"Image": "foo"}, ["vol1"])
    out = normalise_build_result(legacy, fallback_name="foo-1")
    assert len(out) == 1
    assert out[0].name == "foo-1"
    assert out[0].role == "primary"
    assert out[0].config == {"Image": "foo"}
    assert out[0].volumes == ["vol1"]


def test_normalise_single_spec_coerces_role_to_primary():
    spec = ContainerSpec(name="only", config={"Image": "x"})
    assert spec.role == "service"  # default
    out = normalise_build_result(spec, fallback_name="ignored")
    assert len(out) == 1
    assert out[0].role == "primary"


def test_normalise_list_passes_through():
    specs = [
        ContainerSpec(name="a", config={}, role="primary"),
        ContainerSpec(name="b", config={}),
    ]
    out = normalise_build_result(specs, fallback_name="ignored")
    assert len(out) == 2
    assert [s.name for s in out] == ["a", "b"]


def test_normalise_rejects_unknown_shape():
    with pytest.raises(BundleValidationError):
        normalise_build_result("not a build result", fallback_name="x")  # type: ignore


# ── topological_sort ─────────────────────────────────────────────────────────


def _infisical_specs() -> list[ContainerSpec]:
    return [
        ContainerSpec(name="app", config={}, depends_on=["db", "redis"], role="primary", expose_port=8080),
        ContainerSpec(name="db", config={}),
        ContainerSpec(name="redis", config={}),
    ]


def test_topo_sort_infisical_example():
    ordered = topological_sort(_infisical_specs())
    names = [s.name for s in ordered]
    # db and redis can come in either order, but lexicographic tie-break locks
    # it to ["db", "redis", "app"].
    assert names == ["db", "redis", "app"]


def test_topo_sort_cycle_raises():
    a = ContainerSpec(name="a", config={}, depends_on=["b"], role="primary")
    b = ContainerSpec(name="b", config={}, depends_on=["a"])
    with pytest.raises(BundleCycleError):
        topological_sort([a, b])


def test_topo_sort_dangling_dep_raises():
    a = ContainerSpec(name="a", config={}, depends_on=["ghost"], role="primary")
    with pytest.raises(BundleValidationError):
        topological_sort([a])


# ── validate_bundle ──────────────────────────────────────────────────────────


def test_validate_bundle_happy_path():
    validate_bundle(_infisical_specs())


def test_validate_bundle_zero_primaries_fails():
    specs = [ContainerSpec(name="a", config={}), ContainerSpec(name="b", config={})]
    with pytest.raises(BundleValidationError):
        validate_bundle(specs)


def test_validate_bundle_two_primaries_fails():
    specs = [
        ContainerSpec(name="a", config={}, role="primary"),
        ContainerSpec(name="b", config={}, role="primary"),
    ]
    with pytest.raises(BundleValidationError):
        validate_bundle(specs)


def test_validate_bundle_duplicate_names_fails():
    specs = [
        ContainerSpec(name="a", config={}, role="primary"),
        ContainerSpec(name="a", config={}),
    ]
    with pytest.raises(BundleValidationError):
        validate_bundle(specs)


def test_validate_bundle_empty_fails():
    with pytest.raises(BundleValidationError):
        validate_bundle([])


# ── label / id helpers ───────────────────────────────────────────────────────


def test_bundle_id_roundtrip():
    bid = mint_bundle_id("infisical", "prod")
    assert bid == "infisical:prod"
    t, i = parse_bundle_id(bid)
    assert (t, i) == ("infisical", "prod")


def test_parse_bundle_id_rejects_malformed():
    with pytest.raises(ValueError):
        parse_bundle_id("no-colon-here")
    with pytest.raises(ValueError):
        parse_bundle_id(":empty-template")
    with pytest.raises(ValueError):
        parse_bundle_id("empty-instance:")


def test_bundle_labels_shape():
    spec = ContainerSpec(name="app", config={}, role="primary")
    labels = bundle_labels("infisical", "prod", spec)
    assert labels["ageniusdesk.bundle"] == "infisical:prod"
    assert labels["ageniusdesk.bundle.role"] == "primary"
    assert labels["ageniusdesk.bundle.member"] == "app"
    assert labels["com.docker.compose.project"] == "agd-bundle-infisical-prod"
    assert labels["com.docker.compose.service"] == "app"


def test_bundle_network_name():
    assert bundle_network_name("infisical", "prod") == "agd-bundle-infisical-prod-net"


def test_member_container_name():
    assert member_container_name("infisical", "prod", "db") == "agd-infisical-prod-db"


# ── mint_shared_secrets / snapshot ───────────────────────────────────────────


def test_mint_shared_secrets_writes_refs_into_the_store(tmp_path, monkeypatch, tmp_data_dir):
    """Blank secret is minted into the secrets store on the first call and the
    field comes back as a $ref; the second call reuses the stored value."""
    from backend import config as cfg
    from backend.modules.docker_mgr import bundle as bundle_mod
    from backend.modules.docker_mgr import template_state

    monkeypatch.setattr(template_state, "STATE_DIR", tmp_path / "template_state")

    fields = {"instance_name": "test1"}
    out1 = bundle_mod.mint_shared_secrets("infisical", "test1", fields, ["db_password", "encryption_key"])
    assert out1["db_password"] == "$INFISICAL_TEST1_DB_PASSWORD"
    assert out1["encryption_key"] == "$INFISICAL_TEST1_ENCRYPTION_KEY"
    v1 = cfg.resolve_ref(out1["db_password"])
    assert len(v1) >= 16 and not v1.startswith("$")
    # Nothing secret lands in template_state.
    assert template_state.load("bundle:infisical", "test1") == {"_template_id": "infisical", "_instance_name": "test1"}

    out2 = bundle_mod.mint_shared_secrets("infisical", "test1", fields, ["db_password", "encryption_key"])
    assert out2["db_password"] == out1["db_password"]
    assert cfg.resolve_ref(out2["db_password"]) == v1


def test_mint_shared_secrets_user_value_rotates_and_refs_pass_through(tmp_path, monkeypatch, tmp_data_dir):
    from backend import config as cfg
    from backend.modules.docker_mgr import bundle as bundle_mod
    from backend.modules.docker_mgr import template_state

    monkeypatch.setattr(template_state, "STATE_DIR", tmp_path / "template_state")

    out = bundle_mod.mint_shared_secrets("infisical", "test2", {"instance_name": "test2", "db_password": "user-chosen"},
                                         ["db_password", "encryption_key"])
    assert out["db_password"] == "$INFISICAL_TEST2_DB_PASSWORD"
    assert cfg.resolve_ref("$INFISICAL_TEST2_DB_PASSWORD") == "user-chosen"
    # Blank on the next call keeps the stored value; a new raw value rotates it.
    bundle_mod.mint_shared_secrets("infisical", "test2", {"instance_name": "test2"}, ["db_password"])
    assert cfg.resolve_ref("$INFISICAL_TEST2_DB_PASSWORD") == "user-chosen"
    rotated = {"instance_name": "test2", "db_password": "rotated"}
    bundle_mod.mint_shared_secrets("infisical", "test2", rotated, ["db_password"])
    assert cfg.resolve_ref("$INFISICAL_TEST2_DB_PASSWORD") == "rotated"
    # An operator-picked $ref is kept as-is and nothing is written under the canonical name.
    out3 = bundle_mod.mint_shared_secrets("infisical", "t3", {"instance_name": "t3", "db_password": "$SHARED_PG"},
                                          ["db_password"])
    assert out3["db_password"] == "$SHARED_PG" and not cfg.has_secret("INFISICAL_T3_DB_PASSWORD")


def test_mint_shared_secrets_migrates_template_state_values(tmp_path, monkeypatch, tmp_data_dir):
    """Values persisted before the store existed move into it once; the old
    entries stay on disk but are no longer read."""
    from backend import config as cfg
    from backend.modules.docker_mgr import bundle as bundle_mod
    from backend.modules.docker_mgr import template_state

    monkeypatch.setattr(template_state, "STATE_DIR", tmp_path / "template_state")
    template_state.save("bundle:n8n", "old", {"runners_auth_token": "legacy-token"})
    template_state.save("n8n", "old", {"encryption_key": "legacy-key", "db_password": "legacy-pw"})

    out = bundle_mod.mint_shared_secrets("n8n", "old", {"instance_name": "old"},
                                         ["runners_auth_token", "encryption_key", "db_password"])
    assert out == {"instance_name": "old", "runners_auth_token": "$N8N_OLD_RUNNERS_TOKEN",
                   "encryption_key": "$N8N_OLD_ENCRYPTION_KEY", "db_password": "$N8N_OLD_DB_PASSWORD"}
    assert cfg.resolve_ref("$N8N_OLD_RUNNERS_TOKEN") == "legacy-token"
    assert cfg.resolve_ref("$N8N_OLD_ENCRYPTION_KEY") == "legacy-key"
    assert cfg.resolve_ref("$N8N_OLD_DB_PASSWORD") == "legacy-pw"
    assert template_state.load("n8n", "old")["encryption_key"] == "legacy-key"  # archived, not deleted
    # Once in the store, the store wins over a changed legacy entry.
    template_state.save("n8n", "old", {"encryption_key": "changed-on-disk"})
    bundle_mod.mint_shared_secrets("n8n", "old", {"instance_name": "old"}, ["encryption_key"])
    assert cfg.resolve_ref("$N8N_OLD_ENCRYPTION_KEY") == "legacy-key"


def test_save_and_load_bundle_snapshot(tmp_path, monkeypatch):
    from backend.modules.docker_mgr import bundle as bundle_mod
    from backend.modules.docker_mgr import template_state

    monkeypatch.setattr(template_state, "STATE_DIR", tmp_path / "template_state")

    fields = {"instance_name": "x", "port": 8080, "db_password": "foo"}
    bundle_mod.save_bundle_snapshot("infisical", "x", fields)
    snap = bundle_mod.load_bundle_snapshot("infisical", "x")
    assert snap["_fields"] == fields
    assert snap["_template_id"] == "infisical"
    assert snap["_instance_name"] == "x"
