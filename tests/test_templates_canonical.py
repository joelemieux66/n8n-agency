"""Canonical form, diff, merge and parameter edge cases of workflow templates (pure functions, no DB)."""

from __future__ import annotations

import copy

import pytest

from backend.modules.n8n_templates import diff as wfdiff
from backend.modules.n8n_templates import params as tparams
from backend.modules.n8n_templates.fingerprint import (
    canonical,
    fingerprint,
    source_fingerprint,
)


def _node(name, ntype="n8n-nodes-base.set", params=None, creds=None, pos=(0, 0)):
    n = {"id": name.lower(), "name": name, "type": ntype, "typeVersion": 1,
         "position": list(pos), "parameters": params or {}}
    if creds:
        n["credentials"] = creds
    return n


def _wf(nodes, connections=None, settings=None):
    return {"name": "WF", "nodes": nodes, "connections": connections or {},
            "settings": settings if settings is not None else {"executionOrder": "v1"}}


def _fan(order, settings=None):
    targets = [{"node": n, "type": "main", "index": 0} for n in order]
    return _wf([_node("Start"), _node("A"), _node("B")], {"Start": {"main": [targets]}}, settings)


# ── 4857525022: source credential switch ─────────────────────────────────────


def test_source_fingerprint_sees_credential_switch_but_copy_fingerprint_does_not():
    a = _wf([_node("Call", creds={"httpBasicAuth": {"id": "1", "name": "Old"}})])
    b = _wf([_node("Call", creds={"httpBasicAuth": {"id": "2", "name": "New"}})])
    assert fingerprint(a) == fingerprint(b)  # copy drift ignores instance-local ids
    assert source_fingerprint(a) != source_fingerprint(b)
    assert source_fingerprint(a) == source_fingerprint(copy.deepcopy(a))


def test_diff_with_credentials_reports_switch():
    a = _wf([_node("Call", creds={"httpBasicAuth": {"id": "1", "name": "Old"}})])
    b = _wf([_node("Call", creds={"httpBasicAuth": {"id": "2", "name": "New"}})])
    assert wfdiff.diff(a, b)["summary"]["total"] == 0
    d = wfdiff.diff(a, b, credentials=True)
    assert d["summary"]["credentials_changed"] == 1 and d["summary"]["total"] == 1
    field = d["nodes"][0]["fields"][0]
    assert field["path"] == "credentials.httpBasicAuth" and (field["before"], field["after"]) == ("Old", "New")
    assert wfdiff.summarize(d) == "1 credential switched"


# ── 4857525042: connection order ─────────────────────────────────────────────


def test_connection_order_ignored_under_v1():
    assert fingerprint(_fan(["A", "B"])) == fingerprint(_fan(["B", "A"]))


def test_connection_order_kept_under_legacy_v0():
    for settings in ({}, {"executionOrder": "v0"}):
        a, b = _fan(["A", "B"], settings), _fan(["B", "A"], settings)
        assert fingerprint(a) != fingerprint(b)
        d = wfdiff.diff(a, b)
        assert d["connections"] == [{"from": "Start", "output": 0, "kind": "main", "to": "B, A",
                                     "change": "reordered"}]
        assert d["summary"]["total"] == 1


def test_merge_applies_template_reorder_on_v0():
    base = _fan(["A", "B"], {})
    theirs = _fan(["B", "A"], {})
    mine = copy.deepcopy(base)
    merged, conflicts = wfdiff.merge(base, theirs, mine)
    assert not conflicts
    assert [t["node"] for t in merged["connections"]["Start"]["main"][0]] == ["B", "A"]


# ── 4857525227: duplicate node names ─────────────────────────────────────────


def test_duplicate_node_names_are_all_kept():
    wf = _wf([_node("Set", params={"v": 1}), _node("Set", params={"v": 2})])
    assert set(canonical(wf)["nodes"]) == {"Set", "Set (#2)"}
    edited = copy.deepcopy(wf)
    edited["nodes"][0]["parameters"]["v"] = 9
    assert fingerprint(edited) != fingerprint(wf)


def test_merge_keeps_both_duplicate_named_nodes():
    base = _wf([_node("Set", params={"v": 1}), _node("Set", params={"v": 2}), _node("Other")])
    theirs = copy.deepcopy(base)
    theirs["nodes"][2]["parameters"] = {"x": 1}
    merged, conflicts = wfdiff.merge(base, theirs, copy.deepcopy(base))
    assert not conflicts
    assert [n["parameters"].get("v") for n in merged["nodes"] if n["name"] == "Set"] == [1, 2]


# ── 4857525212: target port in connection diff ───────────────────────────────


def test_connection_diff_shows_target_input():
    nodes = [_node("A"), _node("Merge", "n8n-nodes-base.merge")]
    a = _wf(nodes, {"A": {"main": [[{"node": "Merge", "type": "main", "index": 0}]]}})
    b = _wf(nodes, {"A": {"main": [[{"node": "Merge", "type": "main", "index": 1}]]}})
    conns = wfdiff.diff(a, b)["connections"]
    assert {"from": "A", "output": 0, "kind": "main", "to": "Merge", "change": "added",
            "to_kind": "main", "to_input": 1} in conns
    assert {"from": "A", "output": 0, "kind": "main", "to": "Merge", "change": "removed"} in conns


# ── 4857525254: errorWorkflow in merge ───────────────────────────────────────


def test_merge_never_conflicts_on_error_workflow_and_keeps_copys():
    base = _wf([_node("A")], settings={"executionOrder": "v1", "errorWorkflow": "copy-default"})
    theirs = _wf([_node("A")], settings={"executionOrder": "v1", "errorWorkflow": "source-new"})
    mine = _wf([_node("A")], settings={"executionOrder": "v1", "errorWorkflow": "copy-local"})
    merged, conflicts = wfdiff.merge(base, theirs, mine)
    assert not conflicts and merged["settings"]["errorWorkflow"] == "copy-local"


def test_merge_still_merges_other_settings():
    base = _wf([_node("A")], settings={"executionOrder": "v1", "timezone": "UTC"})
    theirs = _wf([_node("A")], settings={"executionOrder": "v1", "timezone": "Europe/Paris"})
    merged, conflicts = wfdiff.merge(base, theirs, copy.deepcopy(base))
    assert not conflicts and merged["settings"]["timezone"] == "Europe/Paris"
    assert "errorWorkflow" not in merged["settings"]


# ── 4857525271: credential refs inside a both-sides node merge ───────────────


def test_merge_node_keeps_hand_switched_credential_despite_template_remap():
    base = _wf([_node("Call", params={"url": "a", "q": "1"}, creds={"httpBasicAuth": {"id": "c1", "name": "C1"}})])
    theirs = _wf([_node("Call", params={"url": "b", "q": "1"}, creds={"httpBasicAuth": {"id": "c2", "name": "C2"}})])
    mine = _wf([_node("Call", params={"url": "a", "q": "2"}, creds={"httpBasicAuth": {"id": "c9", "name": "Mine"}})])
    merged, conflicts = wfdiff.merge(base, theirs, mine)
    assert not conflicts
    node = merged["nodes"][0]
    assert node["parameters"] == {"url": "b", "q": "2"}
    assert node["credentials"] == {"httpBasicAuth": {"id": "c9", "name": "Mine"}}


def test_merge_node_takes_template_credential_type_change():
    base = _wf([_node("Call", params={"url": "a", "q": "1"}, creds={"httpBasicAuth": {"id": "c1"}})])
    theirs = _wf([_node("Call", params={"url": "a", "q": "1"},
                        creds={"httpBasicAuth": {"id": "c1"}, "httpHeaderAuth": {"id": "h1"}})])
    mine = _wf([_node("Call", params={"url": "a", "q": "2"}, creds={"httpBasicAuth": {"id": "c9"}})])
    merged, conflicts = wfdiff.merge(base, theirs, mine)
    assert not conflicts
    assert merged["nodes"][0]["credentials"] == {"httpBasicAuth": {"id": "c9"}, "httpHeaderAuth": {"id": "h1"}}


def test_merge_node_credential_type_sets_both_changed_conflict():
    base = _wf([_node("Call", params={"q": "1"}, creds={"a": {"id": "1"}})])
    theirs = _wf([_node("Call", params={"q": "1"}, creds={"b": {"id": "2"}})])
    mine = _wf([_node("Call", params={"q": "2"}, creds={"c": {"id": "3"}})])
    merged, conflicts = wfdiff.merge(base, theirs, mine)
    assert merged is None and conflicts[0]["field"] == "credentials"


# ── 4857525134: a parameter is applied to all its fields or none ─────────────


def test_apply_is_all_or_nothing_per_parameter():
    definition = _wf([_node("A", params={"id": "x"}), _node("B", params={"id": 5})])
    spec = [{"key": "tid", "fields": [{"node": "A", "path": "id"}, {"node": "B", "path": "id"}]}]
    out, problems = tparams.apply(definition, spec, {"tid": "abc"})
    assert problems and "not a number" in problems[0]
    assert out["nodes"][0]["parameters"]["id"] == "x"
    assert out["nodes"][1]["parameters"]["id"] == 5


def test_apply_writes_all_fields_when_all_convert():
    definition = _wf([_node("A", params={"id": 1}), _node("B", params={"id": 5})])
    spec = [{"key": "tid", "fields": [{"node": "A", "path": "id"}, {"node": "B", "path": "id"}]}]
    out, problems = tparams.apply(definition, spec, {"tid": "7"})
    assert not problems
    assert [n["parameters"]["id"] for n in out["nodes"]] == [7, 7]


# ── 4857525467: non-finite numbers ───────────────────────────────────────────


@pytest.mark.parametrize("value", ["NaN", "nan", "inf", "-Infinity", "1e999", float("nan"), float("inf")])
def test_coerce_rejects_non_finite(value):
    with pytest.raises(ValueError):
        tparams.coerce(value, 1)


def test_check_values_rejects_non_finite():
    definition = _wf([_node("A", params={"n": 1})])
    spec = [{"key": "n", "fields": [{"node": "A", "path": "n"}]}]
    assert tparams.check_values(spec, {"n": "1e999"}, definition)
    assert tparams.check_values(spec, {"n": "2.5"}, definition) == []
