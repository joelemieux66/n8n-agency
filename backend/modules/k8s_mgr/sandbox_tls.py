"""mTLS material for the sandbox service chart (`tls.mode: existingSecret`): one
private CA, a server certificate for the API's registration gRPC listener, a
server certificate for the runners' control listener, and one client
certificate per side. Generated with `cryptography`, written as
`kubernetes.io/tls` Secrets carrying `ca.crt`, never to disk.

The SANs mirror what the chart's own cert-manager template issues, so the
chart's default `serverName` handling verifies them.
"""

from __future__ import annotations

import datetime as dt
import ipaddress  # noqa: F401  (kept for operators extending SANs with IPs)

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .sandbox_values import sandbox_names

CA_DAYS = 3650
LEAF_DAYS = 825


def _key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def _pem_key(key: ec.EllipticCurvePrivateKey) -> str:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()


def _pem_cert(cert: x509.Certificate) -> str:
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def _ca(name: str) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    key = _key()
    now = dt.datetime.now(dt.timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=CA_DAYS))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                         content_commitment=False, key_encipherment=False, data_encipherment=False,
                                         key_agreement=False, encipher_only=False, decipher_only=False),
                           critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    return cert, key


def _leaf(ca: x509.Certificate, ca_key: ec.EllipticCurvePrivateKey, cn: str, *, server: bool,
          dns_names: list[str] | None = None) -> tuple[str, str]:
    key = _key()
    now = dt.datetime.now(dt.timezone.utc)
    builder = (x509.CertificateBuilder()
               .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
               .issuer_name(ca.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=LEAF_DAYS))
               .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
               .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=True, content_commitment=False,
                                            data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                            crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
               .add_extension(x509.ExtendedKeyUsage(
                   [ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False))
    if dns_names:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(d) for d in dns_names]),
                                        critical=False)
    return _pem_cert(builder.sign(ca_key, hashes.SHA256())), _pem_key(key)


def service_dns_names(name: str, namespace: str, *, wildcard: bool = False) -> list[str]:
    out = [name, f"{name}.{namespace}", f"{name}.{namespace}.svc", f"{name}.{namespace}.svc.cluster.local"]
    if wildcard:
        out.append(f"*.{name}.{namespace}.svc.cluster.local")
    return out


def tls_secrets(release: str, namespace: str, *, isolation: str = "privileged",
                labels: dict[str, str] | None = None) -> list[dict]:
    """The four Secrets the chart mounts, from one fresh CA. Call once per release;
    a redeploy keeps the existing Secrets (the deployer checks before calling)."""
    names = sandbox_names(release, isolation)
    ca, ca_key = _ca(f"{names['fullname']}-ca")
    ca_pem = _pem_cert(ca)
    api_server = _leaf(ca, ca_key, names["api"], server=True, dns_names=service_dns_names(names["api"], namespace))
    api_client = _leaf(ca, ca_key, f"{names['api']}-control-client", server=False)
    runner_client = _leaf(ca, ca_key, f"{names['runner']}-registration-client", server=False)
    runner_server = _leaf(ca, ca_key, names["runner"], server=True,
                          dns_names=service_dns_names(names["runner"], namespace, wildcard=True))
    base_labels = {"app.kubernetes.io/managed-by": "ageniusdesk", "ageniusdesk.io/release": release,
                   **(labels or {})}

    def secret(name: str, pair: tuple[str, str]) -> dict:
        cert, key = pair
        return {
            "apiVersion": "v1", "kind": "Secret", "type": "kubernetes.io/tls",
            "metadata": {"name": name, "namespace": namespace, "labels": base_labels},
            "stringData": {"tls.crt": cert, "tls.key": key, "ca.crt": ca_pem},
        }

    return [
        secret(names["tls_api_registration"], api_server),
        secret(names["tls_api_control_client"], api_client),
        secret(names["tls_runner_registration"], runner_client),
        secret(names["tls_runner_control"], runner_server),
    ]
