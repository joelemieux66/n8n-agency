"""The image, the compose files and the chart agree on the user the app runs as (issue #18)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
UID = "10001"
SOCKET = "/var/run/docker.sock"
COMPOSE = {
    "docker-compose.yml": "dashboard",
    "docker-compose.test.yml": "dashboard",
    "docker-compose.staging.yml": "dashboard",
    "deploy/enterprise-stack/compose.yaml": "agd",
    "deploy/local-podman/compose.yaml": "agd",
}
SOCKET_OVERLAYS = {
    "docker-compose.docker-socket.yml": "dashboard",
    "deploy/enterprise-stack/compose.docker-socket.yaml": "agd",
    "deploy/local-podman/compose.docker-socket.yaml": "agd",
}


def test_the_image_ends_on_the_unprivileged_user():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert f"ARG AGD_UID={UID}" in text and f"ARG AGD_GID={UID}" in text
    users = re.findall(r"^USER\s+(\S+)", text, flags=re.M)
    assert users and users[-1] == "${AGD_UID}:${AGD_GID}"
    # Ownership is set before the switch, and nothing after it needs root.
    assert text.index("chown -R") < text.rindex("USER ")
    assert "RUN " not in text[text.rindex("USER "):]


@pytest.mark.parametrize("path,service", sorted(COMPOSE.items()))
def test_compose_runs_the_service_as_that_user(path, service):
    svc = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))["services"][service]
    assert svc["user"] == "${AGD_UID:-%s}:${AGD_GID:-%s}" % (UID, UID)
    # No socket in a base file, so no extra group either: both come from the overlay.
    assert not any(str(v).endswith(f":{SOCKET}") for v in svc.get("volumes", []))
    assert "group_add" not in svc


@pytest.mark.parametrize("path,service", sorted(SOCKET_OVERLAYS.items()))
def test_the_socket_overlay_adds_the_socket_group(path, service):
    svc = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))["services"][service]
    assert any(str(v).endswith(f":{SOCKET}") for v in svc["volumes"])
    assert svc["group_add"] == ["${DOCKER_GID:-0}"], "the app user reaches the socket through its group"


def test_the_chart_runs_the_pod_as_that_user():
    chart = ROOT / "deploy/enterprise-stack-k8s/charts/entstack-platform"
    agd = yaml.safe_load((chart / "values.yaml").read_text(encoding="utf-8"))["agd"]
    pod = agd["podSecurityContext"]
    assert pod["runAsNonRoot"] is True
    assert (pod["runAsUser"], pod["runAsGroup"], pod["fsGroup"]) == (int(UID), int(UID), int(UID))
    assert agd["securityContext"] == {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}
    template = (chart / "templates/agd.yaml").read_text(encoding="utf-8")
    assert ".Values.agd.podSecurityContext" in template and ".Values.agd.securityContext" in template
    assert f"chown -R {UID}:{UID} /app/data" in template
