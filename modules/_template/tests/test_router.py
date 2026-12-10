"""Exercise the routes directly: no host, no network."""

import asyncio
from importlib import import_module
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

# `_template` is a package under modules/ (conftest puts modules/ on sys.path).
prouter = import_module("_template.router")


def _req(role="operator", user="tester"):
    return SimpleNamespace(headers={"x-agd-role": role, "x-agd-user": user})


def test_hello_names_the_trusted_actor():
    out = asyncio.run(prouter.hello(_req(user="ops")))
    assert out["message"].endswith(", ops")


def test_settings_refuse_viewer():
    with pytest.raises(HTTPException) as ei:
        asyncio.run(prouter.save_settings(prouter.SettingsIn(greeting="Hi"), _req(role="viewer")))
    assert ei.value.status_code == 403


def test_settings_save_for_operator():
    out = asyncio.run(prouter.save_settings(prouter.SettingsIn(greeting="Howdy"), _req()))
    assert out["settings"]["greeting"] == "Howdy"
