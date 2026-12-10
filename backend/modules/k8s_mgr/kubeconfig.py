"""Materialise a cluster's credentials for one subprocess call.

A kubeconfig lives in the secrets store as text; it is written to a mode-600
file in a private temp directory for the duration of a call and removed after.
EKS (aws-iam) clusters get a generated kubeconfig whose user runs the `aws eks
get-token` exec plugin, with the IAM key pair passed in the environment.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Optional

import yaml

from .clusters import Cluster, resolve

SAFE_ENV_KEYS = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "LANG", "LC_ALL")


@dataclass
class Session:
    kubeconfig_path: str
    env: dict[str, str]
    context: str = ""

    def kube_args(self) -> list[str]:
        args = ["--kubeconfig", self.kubeconfig_path]
        if self.context:
            args += ["--context", self.context]
        return args

    def helm_args(self) -> list[str]:
        """helm spells the context flag `--kube-context`; `--context` is an unknown flag there."""
        args = ["--kubeconfig", self.kubeconfig_path]
        if self.context:
            args += ["--kube-context", self.context]
        return args


def eks_kubeconfig(cluster: Cluster, endpoint: str = "", ca_data: str = "") -> dict:
    """A kubeconfig for an EKS cluster using the aws exec plugin. `endpoint` and
    `ca_data` come from `aws eks describe-cluster` (cached on the record's extra)."""
    name = cluster.aws_cluster_name
    args = ["eks", "get-token", "--cluster-name", name, "--region", cluster.aws_region, "--output", "json"]
    return {
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [{"name": name, "cluster": {"server": endpoint, "certificate-authority-data": ca_data}}],
        "users": [{"name": name, "user": {"exec": {
            "apiVersion": "client.authentication.k8s.io/v1beta1",
            "command": "aws",
            "args": args,
            "interactiveMode": "Never",
        }}}],
        "contexts": [{"name": name, "context": {"cluster": name, "user": name}}],
        "current-context": name,
    }


def base_env() -> dict[str, str]:
    """A scrubbed environment: no dashboard secrets reach helm, kubectl, or aws."""
    return {k: v for k, v in os.environ.items() if k in SAFE_ENV_KEYS}


@contextlib.contextmanager
def session(cluster: Cluster, *, endpoint: str = "", ca_data: str = "") -> Iterator[Session]:
    tmp = tempfile.mkdtemp(prefix="agd-kube-")
    try:
        os.chmod(tmp, 0o700)
        path = os.path.join(tmp, "config")
        env = base_env()
        env["HOME"] = tmp
        if cluster.auth == "aws-iam":
            ep = endpoint or (cluster.extra or {}).get("eks_endpoint", "")
            ca = ca_data or (cluster.extra or {}).get("eks_ca_data", "")
            text = yaml.safe_dump(eks_kubeconfig(cluster, ep, ca), sort_keys=False)
            env["AWS_REGION"] = cluster.aws_region
            env["AWS_DEFAULT_REGION"] = cluster.aws_region
            key_id = resolve(cluster, cluster.aws_access_key_ref)
            secret = resolve(cluster, cluster.aws_secret_key_ref)
            if key_id and secret and not key_id.startswith("$") and not secret.startswith("$"):
                env["AWS_ACCESS_KEY_ID"] = key_id
                env["AWS_SECRET_ACCESS_KEY"] = secret
            # No keys: the instance/IRSA role of the dashboard host is used.
        else:
            text = resolve(cluster, cluster.kubeconfig_ref)
            if not text or text.startswith("$"):
                raise ValueError("kubeconfig reference did not resolve")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        env["KUBECONFIG"] = path
        yield Session(kubeconfig_path=path, env=env, context=cluster.context or "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def describe_kubeconfig(text: str) -> dict:
    """Non-secret facts about a kubeconfig: contexts, current context, whether it uses an exec plugin."""
    try:
        doc = yaml.safe_load(text) or {}
    except Exception:
        return {"valid": False}
    if not isinstance(doc, dict):
        return {"valid": False}
    users = doc.get("users") or []
    return {
        "valid": isinstance(doc, dict) and "clusters" in doc,
        "contexts": [c.get("name") for c in (doc.get("contexts") or []) if isinstance(c, dict)],
        "current_context": doc.get("current-context", ""),
        "exec_plugin": any(isinstance(u, dict) and "exec" in (u.get("user") or {}) for u in users),
    }


def which(binary: str) -> Optional[str]:
    return shutil.which(binary)
