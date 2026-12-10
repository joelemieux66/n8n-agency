"""Tar-extraction hardening for the community module installer (review F5).

The installer rejected `..` / absolute paths but extracted with a bare
`extractall`, leaving symlink/hardlink members able to escape the staging dir via
their link targets. These tests pin the hardened behavior.
"""

from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest

from backend.modules.modules.installer import _extract_tarball

_TOP = "owner-repo-deadbeef"  # GitHub-style single top-level dir


def _tar(members: list[tuple[tarfile.TarInfo, bytes | None]]) -> bytes:
    """Build a gzipped tar from (TarInfo, payload) pairs."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for info, payload in members:
            if payload is None:
                tf.addfile(info)
            else:
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


def _dir(name: str) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    return info


def test_symlink_member_rejected(tmp_path: Path) -> None:
    link = tarfile.TarInfo(f"{_TOP}/evil")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    data = _tar([(_dir(f"{_TOP}/"), None), (link, None)])

    with pytest.raises(RuntimeError, match="Unsafe link"):
        _extract_tarball(data, tmp_path / "mod")
    assert not (tmp_path / "mod").exists()


def test_hardlink_member_rejected(tmp_path: Path) -> None:
    link = tarfile.TarInfo(f"{_TOP}/evil")
    link.type = tarfile.LNKTYPE
    link.linkname = f"{_TOP}/manifest.json"
    data = _tar([(_dir(f"{_TOP}/"), None), (link, None)])

    with pytest.raises(RuntimeError, match="Unsafe link"):
        _extract_tarball(data, tmp_path / "mod")


def test_parent_traversal_member_rejected(tmp_path: Path) -> None:
    evil = tarfile.TarInfo(f"{_TOP}/../escape")
    data = _tar([(_dir(f"{_TOP}/"), None), (evil, b"x")])

    with pytest.raises(RuntimeError, match="Unsafe path"):
        _extract_tarball(data, tmp_path / "mod")


def test_special_member_rejected(tmp_path: Path) -> None:
    fifo = tarfile.TarInfo(f"{_TOP}/pipe")
    fifo.type = tarfile.FIFOTYPE
    data = _tar([(_dir(f"{_TOP}/"), None), (fifo, None)])

    with pytest.raises(RuntimeError, match="Unsupported tar member type"):
        _extract_tarball(data, tmp_path / "mod")


def test_benign_tarball_extracts(tmp_path: Path) -> None:
    content = b'{"id": "demo"}'
    fi = tarfile.TarInfo(f"{_TOP}/manifest.json")
    data = _tar([(_dir(f"{_TOP}/"), None), (fi, content)])

    dest = _extract_tarball(data, tmp_path / "mod")

    # The single top-level dir's contents are promoted to dest.
    assert (dest / "manifest.json").read_bytes() == content
    assert not (tmp_path / ".mod.staging").exists()  # staging cleaned up
