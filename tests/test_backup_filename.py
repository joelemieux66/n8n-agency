"""The backup download filename carries the instance name; only filename-safe characters reach the header."""

import pytest

from backend.modules.n8n_proxy.router import backup_name_part


@pytest.mark.parametrize(
    ("name", "part"),
    [
        ("Prod EU", "prod-eu"),
        ("ent-k8s", "ent-k8s"),
        ("v2.37_lab", "v2.37_lab"),
        ('x" onmouseover="alert(1)', "x-onmouseover-alert-1"),
        ("<img src=x onerror=alert(1)>", "img-src-x-onerror-alert-1"),
        ('a"\r\nSet-Cookie: x=1', "a-set-cookie-x-1"),
        ("Zürich Büro", "z-rich-b-ro"),
        ("../../etc/passwd", "etc-passwd"),
        ("", "n8n"),
        ("***", "n8n"),
    ],
)
def test_backup_name_part(name, part):
    assert backup_name_part(name) == part
